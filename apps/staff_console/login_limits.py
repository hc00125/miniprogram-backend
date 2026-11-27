from datetime import timedelta
from django.conf import settings
from django.contrib.auth import authenticate
from django.db import connection, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from .models import LoginThrottle
from .permissions import has_console_access

def authenticate_console(request, username, password):
    # Do not trust forwarded headers; remote address is established by the server.
    keys = [('account', username.casefold(), getattr(settings,'STAFF_CONSOLE_LOGIN_MAX_ATTEMPTS',5)),
            ('ip', request.META.get('REMOTE_ADDR',''), getattr(settings,'STAFF_CONSOLE_LOGIN_IP_MAX_ATTEMPTS',30))]
    now = timezone.now()
    period = timedelta(seconds=getattr(settings,'STAFF_CONSOLE_LOGIN_WINDOW_SECONDS',900))
    rows=[]
    with transaction.atomic():
        for kind, value, maximum in sorted(keys):
            key=salted_hmac('staff-console-login-'+kind,value,algorithm='sha256').hexdigest()
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_advisory_xact_lock(%s)',[int.from_bytes(bytes.fromhex(key)[:8],'big',signed=True)])
            row,_=LoginThrottle.objects.get_or_create(key=key,defaults={'window_started_at':now})
            if row.window_started_at + period <= now:
                row.failures=0; row.window_started_at=now; row.save()
            rows.append((row,maximum))
        if any(row.failures>=maximum for row,maximum in rows):
            return None, True
        user=authenticate(request,username=username,password=password)
        if user and has_console_access(user):
            for row,_ in rows:
                row.failures=0; row.save(update_fields=['failures'])
            return user, False
        for row,_ in rows:
            row.failures+=1; row.save(update_fields=['failures'])
        return None, False
