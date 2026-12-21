import io, uuid
from pathlib import Path
from PIL import Image
from django.test import TestCase, Client, override_settings
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from apps.staff_console.models import StaffAccount

class EvidenceTests(TestCase):
    def setUp(self):
        self.u=get_user_model().objects.create_user(username='image-owner')
        self.a=StaffAccount.objects.create(user=self.u,display_name='客服',permissions=['staff_console.access_console','staff_console.credit_boss'])
        self.c=Client();self.c.force_login(self.u); self.c.defaults['HTTP_X_STAFF_ACTOR']=str(self.u.pk)

    def image(self,fmt='PNG'):
        data=io.BytesIO();Image.new('RGB',(10,10),(1,2,3)).save(data,format=fmt)
        return data.getvalue()

    def upload(self,data=None,purpose='credit_boss'):
        return self.c.post('/staff/api/evidence/',{'purpose':purpose,'file':SimpleUploadedFile('../../evil-name.png',data if data is not None else self.image(),content_type='image/png')})

    def test_real_image_is_private_generated_name_and_authenticated_stream(self):
        from apps.staff_console.models import Evidence
        r=self.upload()
        self.assertEqual(r.status_code,201)
        data=r.json()['data'];record=Evidence.objects.get(pk=data['id'])
        self.assertEqual(data['mime'],'image/png')
        self.assertEqual(record.owner_id,self.u.pk)
        self.assertNotIn('evil-name',record.storage_name)
        private=Path(settings.STAFF_CONSOLE_PRIVATE_ROOT)
        self.assertTrue((private/record.storage_name).is_file())
        self.assertFalse(str(private).startswith(str(Path(settings.MEDIA_ROOT))))
        self.assertEqual((private/record.storage_name).stat().st_mode & 0o777,0o600)
        self.assertNotIn(settings.MEDIA_URL,data['file_url'])
        self.assertNotIn('storage_name',r.content.decode())
        download=self.c.get(data['file_url'])
        self.assertEqual(download.status_code,200)
        raw=b''.join(download.streaming_content)
        self.assertEqual(Image.open(io.BytesIO(raw)).format,'PNG')
        self.assertIn('no-store',download['Cache-Control'])
        self.assertEqual(download['X-Content-Type-Options'],'nosniff')
        self.assertEqual(Client().get(data['file_url']).status_code,401)

    def test_invalid_corrupt_and_unsupported_images_rejected(self):
        from apps.staff_console.models import Evidence
        self.c.raise_request_exception=False
        for raw in [b'<svg><script>alert(1)</script></svg>',self.image()[:32],self.image('GIF')]:
            r=self.upload(raw)
            self.assertEqual(r.status_code,400)
        self.assertEqual(Evidence.objects.count(),0)

    @override_settings(STAFF_CONSOLE_EVIDENCE_MAX_BYTES=100)
    def test_upload_byte_limit_is_enforced(self):
        self.assertEqual(self.upload(b'x'*101).status_code,400)

    @override_settings(STAFF_CONSOLE_EVIDENCE_MAX_PIXELS=25)
    def test_upload_pixel_limit_is_enforced(self):
        self.assertEqual(self.upload().status_code,400)

    def test_appended_executable_bytes_are_stripped_by_decode_reencode(self):
        r=self.upload(self.image()+b'<?php evil-content ?>')
        stream=self.c.get(r.json()['data']['file_url'])
        self.assertNotIn(b'evil-content',b''.join(stream.streaming_content))

    def test_other_account_and_removed_purpose_or_access_cannot_download(self):
        r=self.upload();url=r.json()['data']['file_url']
        other=get_user_model().objects.create_user(username='other-image')
        StaffAccount.objects.create(user=other,display_name='另一个',permissions=['staff_console.access_console','staff_console.credit_boss'])
        c=Client();c.force_login(other)
        self.assertEqual(c.get(url).status_code,404)
        self.a.permissions=['staff_console.access_console'];self.a.save()
        self.assertEqual(self.c.get(url).status_code,404)
        self.assertEqual(self.upload().status_code,403)
        self.a.enabled=False;self.a.save()
        self.assertEqual(self.c.get(url).status_code,403)

    def test_storage_path_tampering_never_reads_outside_private_root(self):
        from apps.staff_console.models import Evidence
        r=self.upload();identifier=r.json()['data']['id']
        sentinel=Path(settings.STAFF_CONSOLE_PRIVATE_ROOT).parent/'sentinel.txt'
        sentinel.write_text('must-not-leak')
        Evidence.objects.filter(pk=identifier).update(storage_name='../sentinel.txt')
        response=self.c.get(r.json()['data']['file_url'])
        self.assertEqual(response.status_code,404)

    def test_public_media_root_configuration_is_rejected(self):
        with override_settings(STAFF_CONSOLE_PRIVATE_ROOT=settings.MEDIA_ROOT):
            self.assertEqual(self.upload().status_code,503)

    def test_operation_rejects_foreign_missing_and_wrong_purpose_evidence(self):
        from apps.staff_console.audit import execute_operation
        from apps.staff_console.http import ConsoleError
        identifier=self.upload().json()['data']['id']
        other=get_user_model().objects.create_user(username='foreign-link')
        StaffAccount.objects.create(user=other,display_name='另一个',permissions=['staff_console.access_console','staff_console.credit_boss'])
        def call(actor, ids, action='credit_boss'):
            return execute_operation(actor=actor,operation_id=str(uuid.uuid4()),action=action,target_type='user',target_id=actor.pk,payload={},reason='附件测试',evidence_ids=ids,callback=lambda o:{'before':{},'after':{},'result':{}})
        with self.assertRaises(ConsoleError):call(other,[identifier])
        with self.assertRaises(ConsoleError):call(self.u,[str(uuid.uuid4())])
        self.a.permissions.append('staff_console.debit_boss');self.a.save()
        with self.assertRaises(ConsoleError):call(self.u,[identifier],action='debit_boss')
        op,_=call(self.u,[identifier])
        self.assertEqual(op.evidence_ids,[identifier])
        self.assertEqual(op.evidence.count(),1)
        self.assertEqual(op.evidence.first().owner_id,self.u.pk)
        from django.db import connection, transaction, DatabaseError
        with self.assertRaises(DatabaseError),transaction.atomic():
            with connection.cursor() as c:
                c.execute('DELETE FROM staff_console_operationevidence WHERE operation_id=%s',[str(op.pk)])

    def test_jpeg_and_webp_real_images_and_symlink_escape_protection(self):
        from apps.staff_console.models import Evidence
        for fmt,mime in [('JPEG','image/jpeg'),('WEBP','image/webp')]:
            response=self.upload(self.image(fmt))
            self.assertEqual(response.status_code,201)
            self.assertEqual(response.json()['data']['mime'],mime)
        response=self.upload();record=Evidence.objects.get(pk=response.json()['data']['id'])
        path=Path(settings.STAFF_CONSOLE_PRIVATE_ROOT)/record.storage_name
        sentinel=path.parent.parent/'symlink-sentinel.txt';sentinel.write_text('must-not-leak')
        path.unlink();path.symlink_to(sentinel)
        self.assertEqual(self.c.get(response.json()['data']['file_url']).status_code,404)

    def test_upload_metadata_failure_removes_new_file(self):
        from unittest.mock import patch
        private=Path(settings.STAFF_CONSOLE_PRIVATE_ROOT)
        before=set(private.iterdir()) if private.exists() else set()
        with patch('apps.staff_console.evidence.Evidence.objects.create',side_effect=RuntimeError('metadata failed')):
            response=self.upload()
        self.assertEqual(response.status_code,500)
        self.assertEqual(set(private.iterdir()),before)

    def test_real_csrf_is_required_for_multipart_upload(self):
        c=Client(enforce_csrf_checks=True);c.force_login(self.u)
        self.assertEqual(c.post('/staff/api/evidence/',{'purpose':'credit_boss','file':SimpleUploadedFile('image.png',self.image(),content_type='image/png')}).status_code,403)

    def test_full_audit_reader_requires_both_audit_and_matching_purpose_to_read_others_image(self):
        response=self.upload();url=response.json()['data']['file_url']
        auditor=get_user_model().objects.create_user(username='image-auditor')
        account=StaffAccount.objects.create(user=auditor,display_name='审计员',permissions=['staff_console.access_console','staff_console.view_audit'])
        c=Client();c.force_login(auditor)
        self.assertEqual(c.get(url).status_code,404)
        account.permissions.append('staff_console.credit_boss');account.save()
        stream=c.get(url)
        self.assertEqual(stream.status_code,200)
        self.assertTrue(b''.join(stream.streaming_content))
        account.permissions.remove('staff_console.view_audit');account.save()
        self.assertEqual(c.get(url).status_code,404)

    def test_audited_attachment_metadata_cannot_be_repointed_or_deleted(self):
        from apps.staff_console.audit import execute_operation
        from django.db import connection, transaction, DatabaseError
        identifier=self.upload().json()['data']['id']
        execute_operation(actor=self.u,operation_id=str(uuid.uuid4()),action='credit_boss',target_type='user',target_id=self.u.pk,payload={},reason='稳定截图历史',evidence_ids=[identifier],callback=lambda o:{'before':{},'after':{},'result':{}})
        with self.assertRaises(DatabaseError),transaction.atomic():
            with connection.cursor() as c:
                c.execute('UPDATE staff_console_evidence SET storage_name=%s WHERE id=%s',['changed.png',identifier])
        with self.assertRaises(DatabaseError),transaction.atomic():
            with connection.cursor() as c:
                c.execute('DELETE FROM staff_console_evidence WHERE id=%s',[identifier])
