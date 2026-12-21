"""Frozen staff-custom-v1 contract through real HTTP and PostgreSQL."""
import copy
import json
import uuid
from decimal import Decimal
from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase, Client
from apps.accounts.models import ClientProfile
from apps.catalog.models import GameService, PackageGroup, Package, PlayerType
from apps.dispatch.models import Customer, DispatchReceipt
from apps.earnings.models import PlayerEarning, WalletLedger
from apps.orders.models import Order, OrderItem
from apps.players.models import Player
from apps.staff_console.models import StaffAccount, Operation

PREFIX = '/staff/api/dispatch/custom/'

class CustomFixture:
    def setUp(self):
        self.actor = User.objects.create_user(username='custom-actor', password='synthetic-test-password')
        self.account = StaffAccount.objects.create(user=self.actor, display_name='定制客服', permissions=['staff_console.access_console','dispatch.use_console','staff_console.adjust_renewals','staff_console.replace_roster'])
        self.client = Client(); self.client.force_login(self.actor)
        self.boss = User.objects.create_user(username='custom-boss')
        ClientProfile.objects.get_or_create(user=self.boss, defaults={'nickname':'同名老板','openid':'synthetic-custom-boss'})
        self.customer = Customer.objects.create(nickname='同名老板',user=self.boss,created_by=self.actor)
        self.game = GameService.objects.create(name='合成游戏',code='synthetic-custom')
        self.group = PackageGroup.objects.create(name='合成服务',game_service=self.game)
        self.kind = PlayerType.objects.create(name='合成等级',priority=10)
        self.template = Package.objects.create(name='模板不能冒充成交',group=self.group,base_price=999,player_count=1)
    def post(self,url,data,client=None,actor=None,**headers):
        headers.setdefault('HTTP_X_STAFF_ACTOR',str((actor or self.actor).pk))
        return (client or self.client).post(url,json.dumps(data),content_type='application/json',**headers)
    def payload(self,**kw):
        data={'customer_ref':'customer:'+str(self.customer.pk),'game_service_id':self.game.pk,'group_id':self.group.pk,'product_type':'normal','service_name':'本单定制名称','service_content':'原文要求\n客服：这也属于服务原文','fulfillment_mode':'public','required_players':2,'required_player_types':[{'type_id':self.kind.pk,'count':2}],'target_player_ids':[],'requires_escort_qualification':False,'billing_unit':'hour','hours':2,'unit_price_yuan':'50.01','commission_rate':'0.00','game_id':'选填房间并非本人开打','template_package_id':None,'template_spec_id':None}
        data.update(kw); return data
    def player(self,name):
        user=User.objects.create_user(username=name)
        return Player.objects.create(user=user,name=name,player_type=self.kind,status=Player.STATUS_APPROVED,is_online=True)
    def quoted(self,data=None):
        data=data or self.payload()
        res=self.post(PREFIX+'quote/',data)
        self.assertEqual(res.status_code,200,res.content)
        key=str(uuid.uuid4())
        return dict(data,quote_version=res.json()['quote_version'],received=True,receipt_note='真实合成线下收款说明',request_key=key,operation_id=key),res.json()
    def created(self,data=None):
        raw,q=self.quoted(data)
        res=self.post(PREFIX+'orders/',raw)
        self.assertEqual(res.status_code,201,res.content)
        return Order.objects.get(order_no=res.json()['order_no']),raw,q,res.json()

class CustomDispatchTests(CustomFixture,TestCase):
    def test_purchase_contract_is_write_once_in_postgresql_and_default_is_retained(self):
        from django.db import connection, transaction, DatabaseError
        order,raw,q,dto=self.created()
        original=copy.deepcopy(order.staff_custom_snapshot)
        with self.assertRaises(DatabaseError), transaction.atomic():
            Order.objects.filter(pk=order.pk).update(staff_custom_snapshot={})
        with self.assertRaises(DatabaseError), transaction.atomic():
            Order.objects.filter(pk=order.pk).update(staff_custom_snapshot=dict(original,hours=24))
        order.booked_hours=3;order.save(update_fields=['booked_hours'])
        order.refresh_from_db();self.assertEqual(order.staff_custom_snapshot,original)
        with connection.cursor() as c:
            c.execute("SELECT column_default FROM information_schema.columns WHERE table_name='orders' AND column_name='staff_custom_snapshot'")
            self.assertIn('{}',c.fetchone()[0])
        legacy=Order.objects.create(order_no='SYNTHETIC-LEGACY',package=self.template,boss_wechat='legacy',required_players=1)
        self.assertEqual(legacy.staff_custom_snapshot,{})
        with self.assertRaises(DatabaseError), transaction.atomic():
            Order.objects.filter(pk=legacy.pk).update(staff_custom_snapshot=original)

    def test_targeted_accept_revalidates_type_activation_after_creation(self):
        from rest_framework.test import APIClient
        p=self.player('accept-after-type-revoke')
        order,raw,q,dto=self.created(self.payload(fulfillment_mode='targeted',required_players=1,required_player_types=[],target_player_ids=[p.pk]))
        PlayerType.objects.filter(pk=self.kind.pk).update(is_active=False)
        pc=APIClient();pc.force_authenticate(p.user)
        response=pc.post('/api/player/order/'+order.order_no+'/designation/accept',{},format='json')
        self.assertEqual(response.status_code,400,response.content)
        self.assertFalse(order.order_players.exists());self.assertEqual(order.designations.get().status,'pending')

    def test_internal_carrier_is_db_isolated_and_old_insert_omission_remains_compatible(self):
        from django.db import transaction,DatabaseError,connection
        from rest_framework.test import APIClient
        order,raw,q,dto=self.created()
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            Order.objects.create(order_no='ILLEGAL-CARRIER-SALE',package=order.package,boss_wechat='untrusted',required_players=1,paid=True,total_amount=1)
        for changes in ({'is_active':True},{'owner_player_id':self.player('carrier-owner').pk},{'selling_mode':'public'}):
            with self.assertRaises(DatabaseError),transaction.atomic():Package.objects.filter(pk=order.package_id).update(**changes)
        boss=APIClient();boss.force_authenticate(self.boss)
        self.assertNotIn(order.package_id,[r['id'] for r in boss.get('/api/boss/packages').json()])
        for url,data,expected in [('/api/boss/order/quote',{'package_id':order.package_id,'quantity':1,'booked_hours':1},400),('/api/boss/cart',{'package_id':order.package_id,'quantity':1},404)]:
            self.assertEqual(boss.post(url,data,format='json').status_code,expected)
        legacy=Order.objects.create(order_no='LEGACY-COLUMN-REF',package=self.template,boss_wechat='legacy',required_players=1)
        fields=[f.column for f in Order._meta.concrete_fields if f.column not in ('id','staff_custom_snapshot')]
        with connection.cursor() as c:
            names=','.join(connection.ops.quote_name(n) for n in fields)
            values=','.join('%s' if n=='order_no' else connection.ops.quote_name(n) for n in fields)
            c.execute('INSERT INTO orders ('+names+') SELECT '+values+' FROM orders WHERE id=%s',['LEGACY-OMIT-CUSTOM',legacy.pk])
        self.assertEqual(Order.objects.get(order_no='LEGACY-OMIT-CUSTOM').staff_custom_snapshot,{})

    def test_public_admission_uses_frozen_required_priority_after_config_changes(self):
        from apps.orders.services import grab_order
        from rest_framework.exceptions import ValidationError
        high=PlayerType.objects.create(name='高要求',priority=20)
        order,raw,q,dto=self.created(self.payload(required_player_types=[{'type_id':high.pk,'count':2}]))
        p=self.player('low-priority')
        with self.assertRaises(ValidationError):grab_order(order.order_no,p,p.user)
        high.priority=1;high.save(update_fields=['priority'])
        with self.assertRaises(ValidationError):grab_order(order.order_no,p,p.user)
        self.assertEqual(order.staff_custom_snapshot['qualification_snapshot'][0]['minimum_priority'],20)

    def test_current_permissions_and_dedicated_recovery_hold_on_replay_and_cross_actor_keys(self):
        order,raw,q,dto=self.created()
        generic=self.client.get('/staff/api/operations/'+raw['request_key']+'/')
        self.assertEqual(generic.status_code,403,generic.content)
        for perms in (['staff_console.access_console'],['dispatch.use_console']):
            self.account.permissions=perms;self.account.save(update_fields=['permissions'])
            self.assertEqual(self.post(PREFIX+'orders/',raw).status_code,403)
            self.assertEqual(self.client.get(PREFIX+'submissions/'+raw['request_key']+'/').status_code,403)
        self.account.permissions=['staff_console.access_console','dispatch.use_console'];self.account.save(update_fields=['permissions'])
        other=User.objects.create_user(username='other-custom-staff');StaffAccount.objects.create(user=other,display_name='另客服',permissions=self.account.permissions)
        client=Client();client.force_login(other)
        self.assertEqual(self.post(PREFIX+'orders/',raw,client=client,actor=other).status_code,409)
        self.assertEqual(client.get(PREFIX+'submissions/'+raw['request_key']+'/').status_code,404)
        changed=dict(raw,receipt_note='异内容仍同键');self.assertEqual(self.post(PREFIX+'orders/',changed).status_code,409)
        self.assertEqual(Order.objects.count(),1)

    def test_invalid_types_precision_and_wrong_modes_are_rejected_without_writes(self):
        invalids=[{'product_type':[]},{'fulfillment_mode':{}},{'billing_unit':None},{'hours':True},{'hours':1.5},{'hours':25},{'unit_price_yuan':'NaN'},{'unit_price_yuan':'Infinity'},{'unit_price_yuan':'0'},{'unit_price_yuan':'1.001'},{'unit_price_yuan':10},{'commission_rate':'100.01'},{'commission_rate':'-0.01'},{'commission_rate':0},{'service_name':' '},{'service_name':'n'*81},{'service_content':'c'*301},{'required_players':True},{'required_players':4},{'required_player_types':[{'type_id':self.kind.pk,'count':1}]},{'target_player_ids':[1]},{'requires_escort_qualification':'false'},{'template_spec_id':1}]
        for delta in invalids:
            response=self.post(PREFIX+'quote/',self.payload(**delta))
            self.assertEqual(response.status_code,400,(delta,response.content))
        self.assertFalse(Order.objects.exists());self.assertFalse(DispatchReceipt.objects.exists())

    def test_options_and_paginated_players_use_real_configuration_not_listings(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from apps.catalog.models import PackageSpec
        spec=PackageSpec.objects.create(package=self.template,name='真实规格',price=12.34,commission_rate=Decimal('16.00'))
        order,raw,q,dto=self.created()
        p=self.player('selector-real');offline=self.player('selector-offline');offline.is_online=False;offline.save(update_fields=['is_online'])
        with CaptureQueriesContext(connection) as queries: response=self.client.get(PREFIX+'options/')
        self.assertEqual(response.status_code,200,response.content)
        options=response.json();self.assertEqual(options['schema_version'],'staff-custom-v1')
        self.assertEqual(options['limits']['player_counts'],[1,2,3])
        self.assertEqual({(r['value'],r['billing_unit']) for r in options['product_types']},{('normal','hour'),('fun','hour'),('special','hour'),('guarantee','order')})
        template=next(r for r in options['templates'] if r['id']==self.template.pk)
        self.assertEqual(template['specs'][0]['id'],spec.pk)
        self.assertNotIn(order.package_id,[r['id'] for r in options['templates']])
        self.assertFalse(any(row['sql'].lstrip().split()[0] in ('INSERT','UPDATE','DELETE') for row in queries))
        response=self.client.get(PREFIX+'players/?q=selector-&page=1');self.assertEqual(response.status_code,200,response.content)
        rows=response.json();self.assertEqual(rows['count'],2)
        lookup={r['id']:r for r in rows['results']}
        self.assertTrue(lookup[p.pk]['available']);self.assertFalse(lookup[offline.pk]['available']);self.assertTrue(lookup[offline.pk]['unavailable_reason'])
        self.assertEqual(set(lookup[p.pk]),{'id','name','type_id','type_name','available','unavailable_reason'})

    def test_role_dtos_share_purchase_but_never_staff_finance_or_other_accounts(self):
        from rest_framework.test import APIClient
        from apps.orders.services import grab_order
        order,raw,q,dto=self.created()
        boss=APIClient();boss.force_authenticate(self.boss)
        res=boss.get('/api/boss/order/'+order.order_no)
        self.assertEqual(res.status_code,200,res.content)
        detail=res.json();self.assertEqual(detail.get('content_mode'),'custom')
        for key,val in {'service_name':raw['service_name'],'service_content':raw['service_content'],'billing_unit':'hour','unit_price_yuan':'50.01','purchased_hours':2,'purchased_amount_yuan':'100.02','source':'staff','payment_method':'staff_offline','paid':True,'required_players':2,'package_name':raw['service_name'],'target_players':[]}.items():self.assertEqual(detail[key],val,key)
        for key in ('staff_custom_snapshot','receipt_note','commission_rate','settlement_preview','estimated_income_fish'):self.assertNotIn(key,detail)
        listed=boss.get('/api/boss/orders/me');self.assertEqual(listed.status_code,200,listed.content)
        rows=listed.json();rows=rows['results'] if isinstance(rows,dict) and 'results' in rows else rows
        self.assertEqual(next(r for r in rows if r['order_no']==order.order_no)['service_content'],raw['service_content'])
        other=User.objects.create_user(username='same-nickname-other');ClientProfile.objects.get_or_create(user=other,defaults={'nickname':'其他账号称呼','openid':'synthetic-other'})
        Customer.objects.create(nickname='同名老板',user=other,created_by=self.actor)
        stranger=APIClient();stranger.force_authenticate(other)
        self.assertIn(stranger.get('/api/boss/order/'+order.order_no).status_code,(403,404))
        p=self.player('dto-player');pc=APIClient();pc.force_authenticate(p.user)
        available=pc.get('/api/player/available-orders');self.assertEqual(available.status_code,200,available.content)
        available_dto=next(r for r in available.json() if r['order_no']==order.order_no)
        self.assertEqual(available_dto['service_content'],raw['service_content']);self.assertIn('estimated_income_fish',available_dto)
        grab_order(order.order_no,p,p.user)
        player=pc.get('/api/player/order/'+order.order_no);self.assertEqual(player.status_code,200,player.content)
        for key in ('staff_custom_snapshot','receipt_note','commission_rate','settlement_preview'):self.assertNotIn(key,player.json())
        self.assertEqual(player.json()['purchased_amount_yuan'],'100.02')
        self.assertEqual(player.json()['estimated_income_fish'],q['settlement_preview']['slots'][0]['net_fish'])
        staff=self.client.get('/staff/api/dispatch/orders/'+order.order_no+'/');self.assertEqual(staff.status_code,200,staff.content)
        self.assertEqual(staff.json()['service_name'],raw['service_name']);self.assertEqual(staff.json()['receipt_note'],raw['receipt_note'])
        self.assertNotIn('staff_custom_snapshot',staff.json())

    def test_public_multislot_and_guarantee_escort_keep_frozen_zero_and_full_rates(self):
        from rest_framework.test import APIClient
        from apps.players.escort_models import PlayerEscortQualification
        from apps.orders.services import grab_order,start_timer,complete_order
        for count,product,rate,escort in ((1,'normal','100.00',False),(2,'fun','0.00',False),(3,'guarantee','0.00',True),(2,'special','100.00',False)):
            data=self.payload(required_players=count,required_player_types=[{'type_id':self.kind.pk,'count':count}],product_type=product,commission_rate=rate,requires_escort_qualification=escort,billing_unit='order' if product=='guarantee' else 'hour',hours=None if product=='guarantee' else 2)
            order,raw,q,dto=self.created(data)
            self.assertEqual(order.commission_policy,'product-spec-v1')
            self.assertEqual(order.commission_rate_snapshot,Decimal(rate))
            self.assertEqual(order.escort_requirement_snapshot.requires_escort_qualification,escort)
            self.assertEqual(order.total_amount,50.01 if product=='guarantee' else 100.02)
            players=[self.player('pub-%s-%s'%(product,i)) for i in range(count)]
            if escort:
                for player in players: PlayerEscortQualification.objects.create(player=player,status='approved')
            for player in players: grab_order(order.order_no,player,player.user)
            order.refresh_from_db();self.assertEqual(order.status,Order.STATUS_READY_TO_START)
            start_timer(order,players[0],players[0].user)
            for player in players: complete_order(order,player,player.user)
            earnings=list(order.player_earnings.all())
            self.assertEqual(sum(e.net_amount for e in earnings),Decimal(q['settlement_preview']['net_fish']))
            self.assertTrue(all(e.commission_rate==Decimal(rate) for e in earnings))

    def test_targeted_one_two_three_invite_only_and_real_members_complete_once(self):
        from rest_framework.test import APIClient
        from apps.orders.models import OrderPlayer
        from apps.earnings.settlements import create_order_earnings
        for count in (1,2,3):
            players=[self.player('target-%s-%s'%(count,i)) for i in range(count)]
            order,raw,q,dto=self.created(self.payload(fulfillment_mode='targeted',required_players=count,required_player_types=[],target_player_ids=[p.pk for p in players],commission_rate='37.25',hours=3,unit_price_yuan='10.01'))
            self.assertEqual(order.designations.count(),count)
            self.assertEqual(list(order.designations.order_by('id').values_list('player_id',flat=True)),[p.pk for p in players])
            self.assertFalse(order.order_players.exists());self.assertFalse(order.player_earnings.exists())
            outsider=self.player('outsider-%s'%count);c=APIClient();c.force_authenticate(outsider.user)
            self.assertEqual(c.post('/api/player/order/'+order.order_no+'/designation/accept',{},format='json').status_code,400)
            for index,p in enumerate(players):
                c=APIClient();c.force_authenticate(p.user)
                res=c.post('/api/player/order/'+order.order_no+'/designation/accept',{},format='json')
                self.assertEqual(res.status_code,200,res.content)
                order.refresh_from_db();self.assertEqual(order.status,Order.STATUS_READY_TO_START if index==count-1 else Order.STATUS_WAITING)
            self.assertFalse(order.timer_started_at)
            c=APIClient();c.force_authenticate(players[0].user)
            room=c.post('/api/player/order/'+order.order_no+'/kook-room',{'kook_room_number':'12345'},format='json')
            self.assertEqual(room.status_code,200,room.content)
            res=c.post('/api/player/start-timer',{'order_no':order.order_no},format='json')
            self.assertEqual(res.status_code,200,res.content)
            for index,p in enumerate(players):
                c=APIClient();c.force_authenticate(p.user)
                res=c.post('/api/player/complete',{'order_no':order.order_no},format='json')
                self.assertEqual(res.status_code,200,res.content)
                if index<count-1:self.assertFalse(order.player_earnings.exists())
            order.refresh_from_db();self.assertEqual(order.status,Order.STATUS_COMPLETED)
            earnings=list(order.player_earnings.order_by('id'))
            self.assertEqual(len(earnings),count)
            self.assertEqual(sum(e.gross_amount for e in earnings),Decimal('30.03')*Decimal(str(settings.FISH_CRACKER_EXCHANGE_RATE)))
            self.assertTrue(all(e.commission_rate==Decimal('37.25') for e in earnings))
            preview=q['settlement_preview']
            self.assertEqual(sum(e.net_amount for e in earnings),Decimal(preview['net_fish']))
            for earning,slot in zip(earnings,preview['slots']):
                self.assertEqual((earning.gross_amount,earning.commission_amount,earning.net_amount),tuple(Decimal(slot[k]) for k in ('gross_fish','commission_fish','net_fish')))
                ledger=WalletLedger.objects.get(reference_type='earning',reference_id=earning.pk,entry_type='earning_created')
                self.assertEqual(ledger.delta,earning.net_amount)
            create_order_earnings(order)
            self.assertEqual(order.player_earnings.count(),count)

    def test_public_purchase_is_formal_atomic_offline_and_recoverable(self):
        raw,q=self.quoted()
        self.assertEqual(q['total_amount_yuan'],'100.02')
        self.assertEqual(q['commission_rate'],'0.00')
        self.assertEqual(len(q['settlement_preview']['slots']),2)
        self.assertEqual(Decimal(q['settlement_preview']['net_fish']),Decimal('100.02')*Decimal(str(settings.FISH_CRACKER_EXCHANGE_RATE)))
        res=self.post(PREFIX+'orders/',raw)
        self.assertEqual(res.status_code,201,res.content)
        dto=res.json(); order=Order.objects.get(order_no=dto['order_no'])
        self.assertEqual((order.source,order.payment_method,order.paid,order.status),('staff','staff_offline',True,Order.STATUS_WAITING))
        self.assertEqual((order.boss_user_id,order.customer_id,order.created_by_id),(self.boss.pk,self.customer.pk,self.actor.pk))
        item=OrderItem.objects.get(order=order)
        self.assertEqual((item.package_name,item.description,item.quantity,item.unit_price,item.amount),(raw['service_name'],raw['service_content'],2,50.01,100.02))
        self.assertEqual(order.staff_custom_snapshot['total_amount_yuan'],'100.02')
        self.assertFalse(order.is_custom)
        self.assertEqual(order.package.selling_mode,'staff_custom_internal')
        self.assertFalse(order.package.is_active)
        self.assertIsNone(order.package.owner_player_id)
        self.assertEqual((order.commission_policy,order.commission_rate_snapshot),('product-spec-v1',Decimal('0')))
        self.assertEqual(DispatchReceipt.objects.get(order=order).received_amount,Decimal('100.02'))
        self.assertFalse(order.order_players.exists()); self.assertFalse(order.payments.exists())
        self.assertFalse(PlayerEarning.objects.exists()); self.assertFalse(WalletLedger.objects.exists())
        replay=self.post(PREFIX+'orders/',raw)
        self.assertEqual(replay.status_code,200,replay.content); self.assertEqual(replay.json(),dto)
        recover=self.client.get(PREFIX+'submissions/'+raw['request_key']+'/')
        self.assertEqual(recover.status_code,200,recover.content);self.assertEqual(recover.json(),dto)
        self.assertEqual(dto['request_payload'],raw)
        self.assertEqual((dto['action'],dto['status'],dto['actor_id']),('dispatch.create_custom','succeeded',self.actor.pk))
        self.assertEqual((Order.objects.count(),DispatchReceipt.objects.count(),Operation.objects.filter(action='dispatch.create_custom').count()),(1,1,1))
        self.template.refresh_from_db();self.assertEqual((self.template.name,self.template.base_price,self.template.sold_count),('模板不能冒充成交',999,0))
