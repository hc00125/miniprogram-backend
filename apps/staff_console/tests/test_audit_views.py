import uuid
from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from apps.staff_console.models import StaffAccount
from apps.staff_console.audit import execute_operation

class AuditViewTests(TestCase):
    def test_recovery_and_paginated_history_are_actor_scoped_and_revoke_fresh(self):
        actors=[]
        for name in ['first','second']:
            u=get_user_model().objects.create_user(username=name)
            a=StaffAccount.objects.create(user=u,display_name=name,permissions=['staff_console.access_console'])
            op,_=execute_operation(actor=u,operation_id=str(uuid.uuid4()),action='test',target_type='user',target_id=u.pk,payload={'password':'never-display'},reason='测试',callback=lambda o:{'before':{},'after':{},'result':{'value':'1.0'}})
            actors.append((u,a,op))
        u,a,op=actors[0]; other=actors[1][2]
        c=Client();c.force_login(u)
        response=c.get(f'/staff/api/operations/{op.pk}/')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['data']['result'],{'value':'1.0'})
        self.assertNotIn('request_digest',response.content.decode())
        self.assertNotIn('never-display',response.content.decode())
        self.assertEqual(c.get(f'/staff/api/operations/{other.pk}/').status_code,404)
        results=c.get('/staff/api/audit/').json()['data']
        self.assertEqual(len(results['results']),1)
        self.assertEqual(results['page'],1)
        a.permissions.append('staff_console.view_audit');a.save()
        self.assertEqual(len(c.get('/staff/api/audit/').json()['data']['results']),2)
        self.assertEqual(c.get(f'/staff/api/operations/{other.pk}/').status_code,200)
        a.enabled=False;a.save()
        self.assertEqual(c.get(f'/staff/api/operations/{op.pk}/').status_code,403)
