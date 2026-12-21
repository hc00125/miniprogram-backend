import hashlib
import io
import os
import re
import uuid
import warnings
from pathlib import Path
from PIL import Image, UnidentifiedImageError
from django.conf import settings
from django.http import FileResponse
from .audit import strict_uuid
from .http import api_endpoint, ok, ConsoleError
from .models import Evidence
from .permissions import has_permission

PURPOSES = {name:'staff_console.'+name for name in ('credit_boss','debit_boss','review_applications','review_updates','fine_player','replace_roster')}

def purpose_permission(purpose):
    return PURPOSES.get(purpose) or (purpose if purpose in PURPOSES.values() else None)

def private_root():
    root=Path(getattr(settings,'STAFF_CONSOLE_PRIVATE_ROOT','/var/lib/touchi/staff-evidence')).resolve()
    public=Path(settings.MEDIA_ROOT).resolve()
    if root==public or public in root.parents:
        raise ConsoleError('unsafe_evidence_storage','私有截图存储配置不安全',503)
    return root

def validated_image(file):
    maximum=getattr(settings,'STAFF_CONSOLE_EVIDENCE_MAX_BYTES',5*1024*1024)
    if file is None or file.size>maximum:
        raise ConsoleError('invalid_image','图片缺失或超过大小限制')
    raw=file.read(maximum+1)
    if not raw or len(raw)>maximum:
        raise ConsoleError('invalid_image','图片超过大小限制')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error',Image.DecompressionBombWarning)
            image=Image.open(io.BytesIO(raw))
            fmt=image.format
            if fmt not in ('JPEG','PNG','WEBP') or getattr(image,'n_frames',1)!=1:
                raise ValueError()
            if image.width*image.height>getattr(settings,'STAFF_CONSOLE_EVIDENCE_MAX_PIXELS',20000000):
                raise ValueError()
            image.verify()
            image=Image.open(io.BytesIO(raw));image.load()
            # A fresh pixel-only image strips EXIF, metadata and trailing payloads.
            mode='RGBA' if 'A' in image.getbands() and fmt!='JPEG' else 'RGB'
            clean=Image.new(mode,image.size);clean.paste(image.convert(mode))
            output=io.BytesIO();clean.save(output,format=fmt)
            result=output.getvalue()
            if len(result)>maximum:
                raise ValueError()
            return result,fmt
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ConsoleError('invalid_image','仅接受内容有效的JPEG、PNG或WebP静态图片')

@api_endpoint(None,['POST'])
def upload(request):
    purpose=request.POST.get('purpose','')
    permission=purpose_permission(purpose)
    if not permission or not has_permission(request.user,permission):
        raise ConsoleError('permission_denied','没有此截图用途权限',403)
    raw,fmt=validated_image(request.FILES.get('file'))
    extension={'PNG':'png','JPEG':'jpg','WEBP':'webp'}[fmt]
    root=private_root();root.mkdir(parents=True,exist_ok=True,mode=0o700)
    identifier=uuid.uuid4();storage_name=str(identifier)+'.'+extension
    path=root/storage_name
    try:
        fd=os.open(str(path),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'wb') as output:
            output.write(raw)
        evidence=Evidence.objects.create(id=identifier,owner=request.user,purpose=purpose,storage_name=storage_name,mime='image/'+('jpeg' if fmt=='JPEG' else extension),size=len(raw),sha256=hashlib.sha256(raw).hexdigest())
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return ok({'id':str(evidence.pk),'file_url':f'/staff/api/evidence/{evidence.pk}/file/','mime':evidence.mime,'size':evidence.size},201)

@api_endpoint(None,['GET'])
def download(request,evidence_id):
    evidence=Evidence.objects.filter(pk=strict_uuid(evidence_id)).first()
    if evidence is None or not has_permission(request.user,purpose_permission(evidence.purpose)):
        raise ConsoleError('evidence_not_found','未找到可读取的截图',404)
    if evidence.owner_id!=request.user.pk and not has_permission(request.user,'staff_console.view_audit'):
        raise ConsoleError('evidence_not_found','未找到可读取的截图',404)
    root=private_root()
    if not re.fullmatch(r'[0-9a-f-]{36}\.(png|jpg|webp)',evidence.storage_name):
        raise ConsoleError('evidence_not_found','未找到可读取的截图',404)
    path=root/evidence.storage_name
    if path.resolve().parent!=root or path.is_symlink():
        raise ConsoleError('evidence_not_found','未找到可读取的截图',404)
    try:
        fd=os.open(str(path),os.O_RDONLY|os.O_NOFOLLOW)
    except OSError:
        raise ConsoleError('evidence_not_found','未找到可读取的截图',404)
    response=FileResponse(os.fdopen(fd,'rb'),content_type=evidence.mime)
    response['X-Content-Type-Options']='nosniff'
    response['Content-Disposition']='inline; filename="'+str(evidence.pk)+'.'+evidence.storage_name.rsplit('.',1)[1]+'"'
    return response


def validate_evidence(actor, evidence_ids, permission=None):
    if len(evidence_ids)>10 or len(set(evidence_ids))!=len(evidence_ids):
        raise ConsoleError('invalid_evidence','截图数量或列表不符合要求')
    records=list(Evidence.objects.filter(pk__in=evidence_ids))
    if len(records)!=len(evidence_ids):
        raise ConsoleError('invalid_evidence','截图不存在')
    for record in records:
        purpose=purpose_permission(record.purpose)
        if record.owner_id!=actor.pk or not has_permission(actor,purpose) or (permission and purpose!=permission):
            raise ConsoleError('invalid_evidence','截图归属或用途不匹配',403)
    return records
