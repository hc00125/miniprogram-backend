"""The actual frozen old completion writer reads new synthetic purchases."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from django.test import TransactionTestCase
from django.db import connection
from apps.dispatch.tests.test_custom import CustomFixture

class CustomLegacyWriterTests(CustomFixture,TransactionTestCase):
    def test_frozen_baseline_completion_keeps_custom_guarantee_zero_commission(self):
        from apps.orders.services import grab_order,start_timer
        from apps.orders.models import Order
        from apps.players.escort_models import PlayerEscortQualification
        from apps.earnings.models import WalletLedger
        order,raw,q,dto=self.created(self.payload(product_type='guarantee',billing_unit='order',hours=None,required_players=3,required_player_types=[{'type_id':self.kind.pk,'count':3}],requires_escort_qualification=True,commission_rate='0.00'))
        ps=[self.player('old-completion-'+str(i)) for i in range(3)]
        for p in ps:
            PlayerEscortQualification.objects.create(player=p,status='approved')
            grab_order(order.order_no,p,p.user)
        start_timer(order,ps[0],ps[0].user)
        root=Path(os.environ['CANDIDATE_ROOT']).parent
        baseline=Path('/root/.hermes/backups/renewal-overtime-isolated-20261104/candidate');harness=root/'harness'
        self.assertTrue((baseline/'apps/orders/services.py').is_file())
        env=dict(os.environ,CANDIDATE_ROOT=str(baseline),PYTHONPATH=str(harness)+':'+str(baseline),CUSTOM_TEST_DB=connection.settings_dict['NAME'],CUSTOM_ORDER_NO=order.order_no,PYTHONDONTWRITEBYTECODE='1')
        script='''
import os,sys,json,hashlib
from pathlib import Path
import isolated_settings as conf
conf.DATABASES['default']['NAME']=os.environ['CUSTOM_TEST_DB']
import django;django.setup()
import psycopg2
from django.db import connection
from apps.orders import services
from apps.orders.models import Order
assert sys.version.split()[0]=='3.9.21'
assert psycopg2.__version__.startswith('2.9.12')
assert Path(services.__file__).absolute()==Path(os.environ['CANDIDATE_ROOT'])/'apps/orders/services.py'
with connection.cursor() as c:
 c.execute('SELECT current_database(),current_user,inet_server_addr(),system_identifier::text FROM pg_control_system()')
 assert c.fetchone()==(os.environ['CUSTOM_TEST_DB'],conf.PG_IDENTITY['role'],None,conf.PG_IDENTITY['system_identifier'])
order=Order.objects.get(order_no=os.environ['CUSTOM_ORDER_NO'])
for member in list(order.order_players.select_related('player__user').order_by('id')):
 services.complete_order(order,member.player,member.player.user)
order.refresh_from_db()
print('FROZEN_WRITER_RESULT '+json.dumps(dict(source=str(services.__file__),sha256=hashlib.sha256(Path(services.__file__).read_bytes()).hexdigest(),python=sys.version.split()[0],driver=psycopg2.__version__,status=order.status,count=order.player_earnings.count())))
'''
        res=subprocess.run([sys.executable,'-B','-c',script],cwd=baseline,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=30)
        print('FROZEN_WRITER_STDOUT',res.stdout,flush=True)
        self.assertEqual(res.returncode,0,res.stderr)
        order.refresh_from_db();self.assertEqual(order.status,Order.STATUS_COMPLETED)
        self.assertEqual(order.player_earnings.count(),3)
        self.assertEqual(sum(e.net_amount for e in order.player_earnings.all()),sum(e.gross_amount for e in order.player_earnings.all()))
        self.assertTrue(all(e.commission_rate==0 for e in order.player_earnings.all()))
        self.assertEqual(WalletLedger.objects.filter(entry_type='earning_created').count(),3)
