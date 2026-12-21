from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.password_validation import validate_password
from django.db import IntegrityError
from django.core.paginator import Paginator
from django.views.decorators.debug import sensitive_variables, sensitive_post_parameters
from .audit import execute_operation
from .http import api_endpoint, ok, body, ConsoleError
from .models import StaffAccount
from .permissions import permission_list, display_name, PERMISSIONS, has_permission

def account_data(account):
    return {'id':account.user_id,'username':account.user.get_username(),'display_name':account.display_name,'enabled':account.enabled,'permissions':list(account.permissions)}

@api_endpoint(None, ['GET'])
def me(request):
    return ok({'id':request.user.pk,'display_name':display_name(request.user),'permissions':permission_list(request.user)})

def valid_permissions(actor, values):
    if not isinstance(values,list) or any(not isinstance(p,str) or p not in PERMISSIONS for p in values) or len(set(values))!=len(values):
        raise ConsoleError('invalid_permissions','权限列表不正确')
    if not get_user_model().objects.filter(pk=actor.pk,is_active=True,is_superuser=True).exists() and any(not has_permission(actor,p) for p in values):
        raise ConsoleError('permission_denied','只能授予自己拥有的权限',403)
    return values

@sensitive_variables('data', 'password')
def create_account(actor, data):
    username=data.get('username',''); name=data.get('display_name','')
    password=data.get('password',''); enabled=data.get('enabled',True)
    permissions=valid_permissions(actor,data.get('permissions',[]))
    User=get_user_model()
    if not isinstance(username,str) or not username or len(username)>150 or not isinstance(name,str) or not name.strip() or len(name)>100 or type(enabled) is not bool:
        raise ConsoleError('invalid_account','账号资料不正确')
    User._meta.get_field('username').run_validators(username)
    if not isinstance(password,str) or len(password)<8 or len(password)>1024:
        raise ConsoleError('invalid_password','密码长度不符合要求')
    validate_password(password,User(username=username))
    def callback(operation):
        if not has_permission(actor,'staff_console.manage_accounts'):
            raise ConsoleError('permission_denied','账号管理权限已撤销',403)
        valid_permissions(actor,permissions)
        try:
            user=User.objects.create_user(username=username,password=password,is_staff=False,is_superuser=False)
            account=StaffAccount.objects.create(user=user,display_name=name,enabled=enabled,permissions=permissions)
        except IntegrityError:
            raise ConsoleError('account_conflict','账号已存在',409)
        result=account_data(account)
        return {'before':{},'after':result,'result':result}
    return execute_operation(actor=actor,operation_id=data.get('operation_id'),action='account.create',target_type='user',target_id=username,payload=data,reason=data.get('reason') or '创建员工账号',callback=callback)

@api_endpoint('staff_console.manage_accounts', ['GET', 'POST'])
@sensitive_post_parameters('password')
def accounts(request):
    if request.method=='GET':
        page=Paginator(StaffAccount.objects.select_related('user').order_by('user_id'),25).get_page(request.GET.get('page','1'))
        return ok({'results':[account_data(a) for a in page],'page':page.number,'pages':page.paginator.num_pages,'count':page.paginator.count})
    op,replayed=create_account(request.user,body(request))
    return ok(dict(op.result,operation_id=str(op.pk),replayed=replayed),status=200 if replayed else 201)

@sensitive_variables('data', 'password')
def mutate_account(actor, user_id, kind, data):
    if user_id==actor.pk:
        raise ConsoleError('self_management_forbidden','不能修改自己的员工权限或状态',403)
    User=get_user_model()
    target=User.objects.filter(pk=user_id).first()
    if target and (target.is_superuser or target.is_staff):
        raise ConsoleError('protected_account','不能修改后台管理员账号',403)
    if target is None or not StaffAccount.objects.filter(user_id=user_id).exists():
        raise ConsoleError('account_not_found','员工账号不存在',404)
    if kind=='permissions':
        values=valid_permissions(actor,data.get('permissions'))
    elif kind=='status':
        values=data.get('enabled')
        if type(values) is not bool:
            raise ConsoleError('invalid_status','enabled必须是布尔值')
    elif kind=='reset-password':
        password=data.get('password')
        if not isinstance(password,str) or len(password)<8 or len(password)>1024:
            raise ConsoleError('invalid_password','密码长度不符合要求')
        validate_password(password,target)
    else:
        raise ConsoleError('invalid_action','操作不支持')
    def callback(operation):
        if not has_permission(actor,'staff_console.manage_accounts'):
            raise ConsoleError('permission_denied','账号管理权限已撤销',403)
        if kind=='permissions':
            valid_permissions(actor,values)
        user=User.objects.select_for_update().get(pk=user_id)
        if user.is_superuser or user.is_staff:
            raise ConsoleError('protected_account','不能修改后台管理员账号',403)
        account=StaffAccount.objects.select_for_update().get(user_id=user_id)
        before=account_data(account)
        if kind=='permissions':
            account.permissions=values
            account.save(update_fields=['permissions'])
        elif kind=='status':
            account.enabled=values
            account.save(update_fields=['enabled'])
        else:
            user.set_password(password)
            user.save(update_fields=['password'])
        after=account_data(account)
        if kind=='reset-password':
            after=dict(after,password_reset=True)
        return {'before':before,'after':after,'result':after}
    return execute_operation(actor=actor,operation_id=data.get('operation_id'),action='account.'+kind,target_type='user',target_id=str(user_id),payload=data,reason=data.get('reason') or '管理员修改员工账号',callback=callback)

@api_endpoint('staff_console.manage_accounts',['POST'])
@sensitive_post_parameters('password')
def account_mutation(request,user_id,kind):
    op,replayed=mutate_account(request.user,user_id,kind,body(request))
    return ok(dict(op.result,operation_id=str(op.pk),replayed=replayed))

@api_endpoint(None, ['POST'])
@sensitive_post_parameters('current_password', 'new_password')
@sensitive_variables('data', 'current_password', 'new_password')
def change_password(request):
    data=body(request)
    current_password=data.get('current_password')
    new_password=data.get('new_password')
    changed_user=[]
    if not isinstance(current_password,str) or not isinstance(new_password,str) or not 8<=len(new_password)<=1024 or len(current_password)>1024:
        raise ConsoleError('invalid_password','密码格式或长度不符合要求')
    def callback(operation):
        user=get_user_model().objects.select_for_update().get(pk=request.user.pk)
        if not has_permission(user,'staff_console.access_console'):
            raise ConsoleError('permission_denied','工作台访问资格已撤销',403)
        if not user.check_password(current_password):
            raise ConsoleError('invalid_current_password','当前密码不正确')
        validate_password(new_password,user)
        user.set_password(new_password)
        user.save(update_fields=['password'])
        changed_user.append(user)
        result={'id':user.pk,'password_changed':True}
        return {'before':{},'after':result,'result':result}
    op,replayed=execute_operation(actor=request.user,operation_id=data.get('operation_id'),action='account.change-password',target_type='user',target_id=str(request.user.pk),payload=data,reason='本人修改密码',callback=callback)
    # Use exactly the hash set under our row lock, never a later admin reset.
    # Replay did not change a password and must not renew a different hash.
    if not replayed:
        update_session_auth_hash(request,changed_user[0])
    return ok(dict(op.result,operation_id=str(op.pk),replayed=replayed))
