# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    settings.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

#
import os
import sys
from pathlib import Path
from django.utils.translation import gettext_lazy as _
from decouple import config, Csv

# Basis-Verzeichnisse
# CODE_DIR zeigt auf das aktuelle Verzeichnis (über Symlink auf aktuelle Version)
CODE_DIR = Path(__file__).resolve().parent.parent

# BASE_DIR bleibt für relative Pfade im Code
BASE_DIR = CODE_DIR

# Prüfe ob wir in Produktion sind (Pfad enthält /data/appl/mcc)
# Oder über Umgebungsvariable
if os.environ.get('MCC_ENV') == 'production' or '/data/appl/mcc' in str(CODE_DIR):
    DATA_DIR = Path('/data/var/mcc')                   # Daten-Verzeichnis
    APP_DIR = Path('/data/appl/mcc')                    # App-Verzeichnis (für .env und venv)
else:
    # Entwicklung: relative Pfade oder lokale Verzeichnisse
    DATA_DIR = BASE_DIR / 'data'  # Fallback zu altem Verhalten
    APP_DIR = BASE_DIR  # .env im Projektverzeichnis

# Container and Compose set these explicitly. Inside an image, CODE_DIR is /app,
# so the /data/appl/mcc heuristic does not apply.
if os.environ.get('MCC_DATA_DIR'):
    DATA_DIR = Path(os.environ['MCC_DATA_DIR'])
if os.environ.get('MCC_APP_DIR'):
    APP_DIR = Path(os.environ['MCC_APP_DIR'])

# .env Datei explizit aus /data/appl/mcc/.env laden
ENV_FILE = APP_DIR / '.env'
if not ENV_FILE.exists():
    # Fallback für Entwicklung: Suche .env im Projektverzeichnis
    ENV_FILE = BASE_DIR / '.env'

# Lade .env Datei manuell in os.environ (vor allen config()-Aufrufen)
if ENV_FILE.exists():
    with open(ENV_FILE, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                key, value = line.split('=', 1)
                key = key.strip()
                # Compose and the process environment win. The mounted .env is for
                # host-side manage.py (127.0.0.1); inside the container POSTGRES_HOST
                # must stay "postgres".
                if key in os.environ:
                    continue
                value = value.strip('"\'')
                os.environ[key] = value.strip()

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = config('SECRET_KEY', default='django-insecure-YOUR_SECRET_KEY_HERE')

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = config('DEBUG', default=True, cast=bool)

# Gunicorn:8001 is not public (Apache terminates HTTPS on 443). Allow any Host
# so LAN IPs work without editing config. Override via .env only if needed.
ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='*', cast=Csv())

# Canonical public DNS names (CSRF / WebSocket helpers; not a substitute for ALLOWED_HOSTS).
MCC_PUBLIC_HOSTNAMES = [
    'mycyclingcity.de',
    'admin.mycyclingcity.de',
    'api.mycyclingcity.de',
    'game.mycyclingcity.de',
    'map.mycyclingcity.de',
    'mycyclingcity.net',
]

# HTTPS origins behind Apache. Override via .env only for staging/alternate domains.
_CSRF_DEFAULT = ','.join(f'https://{h}' for h in MCC_PUBLIC_HOSTNAMES)
CSRF_TRUSTED_ORIGINS = config(
    'CSRF_TRUSTED_ORIGINS',
    default=_CSRF_DEFAULT,
    cast=Csv(),
)
# Isolated HIL DEV-WLAN on lab host (tablet Admin); append unless .env overrides fully.
_MCC_HIL_DEV_LAB_CSRF = (
    'http://10.42.0.1:8001',
    'http://127.0.0.1:8001',
)
CSRF_TRUSTED_ORIGINS = list(dict.fromkeys([*CSRF_TRUSTED_ORIGINS, *_MCC_HIL_DEV_LAB_CSRF]))

# AJAX dashboards (Bau-/Spieler-Sessions) expect JSON on CSRF failure, not HTML 403.
CSRF_FAILURE_VIEW = 'config.csrf.csrf_failure'

# Cap GET/POST field count (DoS mitigation). Staff admin still has large inlines (e.g. milestones).
DATA_UPLOAD_MAX_NUMBER_FIELDS = 3000

# 2. SSL/HTTPS-Proxy-Header (CRITICAL for security)
# This tells Django to trust the 'X-Forwarded-Proto' header,
# which you set in your Apache configuration.
# This header is needed because your application runs on port 8001 (HTTP),
# but the client connects via port 443 (HTTPS).
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# 3. CSRF-Cookies and Sessions (Optional, but recommended for SSL proxies)
# Ensures that the session cookie is only sent over HTTPS
# In development (DEBUG=True) these should be False, in production True
# If not explicitly set, automatically decided based on DEBUG
SESSION_COOKIE_SECURE = config('SESSION_COOKIE_SECURE', default=not DEBUG, cast=bool)
CSRF_COOKIE_SECURE = config('CSRF_COOKIE_SECURE', default=not DEBUG, cast=bool)

# 4. Security Settings for Production Deployment
# These settings are only active when DEBUG=False (production mode)
# Note: Since the app runs behind Apache proxy (which handles SSL termination),
# SECURE_SSL_REDIRECT is set but Apache should handle redirects in practice.

# HTTP Strict Transport Security (HSTS)
# Only enable in production (when DEBUG=False)
# 31536000 seconds = 1 year
SECURE_HSTS_SECONDS = config('SECURE_HSTS_SECONDS', default=31536000 if not DEBUG else 0, cast=int)
if SECURE_HSTS_SECONDS > 0:
    SECURE_HSTS_INCLUDE_SUBDOMAINS = config('SECURE_HSTS_INCLUDE_SUBDOMAINS', default=True, cast=bool)
    SECURE_HSTS_PRELOAD = config('SECURE_HSTS_PRELOAD', default=True, cast=bool)

# SSL Redirect (Django will redirect HTTP to HTTPS)
# Note: In practice, Apache should handle this, but Django's check --deploy requires it
SECURE_SSL_REDIRECT = config('SECURE_SSL_REDIRECT', default=not DEBUG, cast=bool)

# Validate SECRET_KEY in production
if not DEBUG and (SECRET_KEY.startswith('django-insecure-') or len(SECRET_KEY) < 50):
    import warnings
    warnings.warn(
        "SECURITY WARNING: SECRET_KEY is insecure! "
        "Please generate a long, random SECRET_KEY (at least 50 characters) "
        "and set it in your .env file.",
        UserWarning
    )

SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

# Application definition

INSTALLED_APPS = [
    # Built-in Django applications
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',

    # Local applications
    'api',
    'kiosk',
    'iot',
    'eventboard',  # Must be before mgmt so Event models are available when mgmt/admin.py imports them
    'mgmt',
    'minecraft',
    'luanti',
    'game',
    'map',
    'ranking',
    'leaderboard',
    'dynamo',
]

try:
    import channels  # noqa: F401

    _CHANNELS_AVAILABLE = True
except ImportError:
    _CHANNELS_AVAILABLE = False

if _CHANNELS_AVAILABLE and 'channels' not in INSTALLED_APPS:
    INSTALLED_APPS.append('channels')

ASGI_APPLICATION = 'config.asgi.application'

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    
    # Timezone middleware for admin interface (after SessionMiddleware to access cookies)
    'config.middleware.TimezoneMiddleware',
    
    # IMPORTANT for i18n/L10n
    'django.middleware.locale.LocaleMiddleware',
    
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    
    # Maintenance mode middleware (after AuthenticationMiddleware to check user.is_superuser)
    'mgmt.middleware_maintenance.MaintenanceModeMiddleware',
    
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    
    # Ensure LoggingConfig background thread is running in each worker
    'mgmt.middleware_logging_config.LoggingConfigMiddleware',
    
    # Request logging for performance analysis
    'mgmt.middleware_request_logging.RequestLoggingMiddleware',
]

ROOT_URLCONF = 'config.urls'  # Or your main URL configuration path

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [CODE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'django.template.context_processors.i18n',
                'config.context_processors.languages',
                'config.context_processors.kiosk_update_intervals',
                'config.context_processors.project_version',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'


# Database
# https://docs.djangoproject.com/en/5.0/ref/settings/#databases

# DB_ENGINE: explicit in .env, or postgresql when POSTGRES_PASSWORD is set (DEV/Compose).
_db_engine_cfg = str(config('DB_ENGINE', default='')).strip().lower()
if _db_engine_cfg in ('postgresql', 'postgres'):
    DB_ENGINE = 'postgresql'
elif _db_engine_cfg == 'sqlite':
    DB_ENGINE = 'sqlite'
elif config('POSTGRES_PASSWORD', default=''):
    DB_ENGINE = 'postgresql'
else:
    DB_ENGINE = 'sqlite'

if DB_ENGINE == 'postgresql':
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': config('POSTGRES_DB', default='mcc'),
            'USER': config('POSTGRES_USER', default='mcc'),
            'PASSWORD': config('POSTGRES_PASSWORD', default=''),
            'HOST': config('POSTGRES_HOST', default='127.0.0.1'),
            'PORT': config('POSTGRES_PORT', default='5432'),
            'CONN_MAX_AGE': config('DB_CONN_MAX_AGE', default=0, cast=int),
            'CONN_HEALTH_CHECKS': True,
            'TEST': {
                'NAME': config('POSTGRES_TEST_DB', default='test_mcc'),
            },
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': DATA_DIR / 'db' / 'db.sqlite3',
            'OPTIONS': {
                'timeout': 30,  # Increase timeout to 30 seconds for high concurrency
            },
        }
    }

# SQLite-specific optimizations for high concurrency
# These are applied via database connection signals
def configure_sqlite_connection(sender, connection, **kwargs):
    """Configure SQLite connection for better concurrency with retry mechanism."""
    if connection.vendor == 'sqlite':
        import time
        from django.db.utils import OperationalError
        
        # Retry mechanism for PRAGMA commands
        max_retries = 5
        base_delay = 0.01
        
        for attempt in range(max_retries):
            try:
                with connection.cursor() as cursor:
                    # Enable WAL mode (Write-Ahead Logging) for better concurrency
                    # WAL mode allows multiple readers and one writer simultaneously
                    cursor.execute("PRAGMA journal_mode=WAL;")
                    # Set busy timeout to 30 seconds (30000 milliseconds)
                    cursor.execute("PRAGMA busy_timeout=30000;")
                    # Optimize for concurrent reads (NORMAL is faster than FULL, still safe)
                    cursor.execute("PRAGMA synchronous=NORMAL;")
                    # Increase cache size for better performance (64MB)
                    cursor.execute("PRAGMA cache_size=-64000;")
                    # Set page size for better performance (if not already set)
                    try:
                        cursor.execute("PRAGMA page_size=4096;")
                    except:
                        pass  # Page size can only be set when database is empty
                # Success, break out of retry loop
                break
            except OperationalError as e:
                error_str = str(e).lower()
                if 'database is locked' in error_str or 'locked' in error_str:
                    if attempt < max_retries - 1:
                        delay = base_delay * (2 ** attempt)
                        time.sleep(delay)
                        continue
                    else:
                        # Log but don't fail - connection will still work, just not optimized
                        import logging
                        logger = logging.getLogger(__name__)
                        logger.warning(
                            f"[configure_sqlite_connection] Could not configure SQLite PRAGMA settings "
                            f"after {max_retries} attempts. Connection will still work but may be slower."
                        )
                        break
                else:
                    # Not a lock error, re-raise
                    raise
            except Exception as e:
                # Other errors, log but don't fail
                import logging
                logger = logging.getLogger(__name__)
                logger.warning(
                    f"[configure_sqlite_connection] Error configuring SQLite: {e}. "
                    f"Connection will still work."
                )
                break

# Connect the signal
from django.db.backends.signals import connection_created
connection_created.connect(configure_sqlite_connection)


# Cache configuration
# Use local memory cache for development (fast, but not shared across processes)
# For production with multiple Gunicorn workers, consider using Redis or Memcached
REDIS_URL = config('REDIS_URL', default='')
if REDIS_URL:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.redis.RedisCache',
            'LOCATION': REDIS_URL,
        }
    }
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'leaderboard-cache',
            'OPTIONS': {
                'MAX_ENTRIES': 1000,
            }
        }
    }

# MQTT (Phase 5) — broker hostname for ESP32 clients (HIL: 10.42.0.1 via compose env)
# Internal ingest/publisher stay on plain 1883; devices use MQTTS 8883.
MQTT_BROKER_HOST = config('MQTT_BROKER_HOST', default='mosquitto')
MQTT_BROKER_PORT = config('MQTT_BROKER_PORT', default=1883, cast=int)
MQTT_CLIENT_HOST = config('MQTT_CLIENT_HOST', default='127.0.0.1')
MQTT_CLIENT_TLS = config('MQTT_CLIENT_TLS', default=True, cast=bool)
MQTT_CLIENT_PORT = config(
    'MQTT_CLIENT_PORT',
    default=8883 if MQTT_CLIENT_TLS else 1883,
    cast=int,
)
MQTT_TOPIC_PREFIX = config('MQTT_TOPIC_PREFIX', default='mcc/device')
MQTT_INGEST_USERNAME = config('MQTT_INGEST_USERNAME', default='mcc_ingest')
MQTT_INGEST_PASSWORD = config('MQTT_INGEST_PASSWORD', default='')
MQTT_PUBLISH_USERNAME = config('MQTT_PUBLISH_USERNAME', default=MQTT_INGEST_USERNAME)
MQTT_PUBLISH_PASSWORD = config('MQTT_PUBLISH_PASSWORD', default=MQTT_INGEST_PASSWORD)
MQTT_MOTION_STALE_MS = config('MQTT_MOTION_STALE_MS', default=800, cast=int)
# ~30 ms so 25–30 Hz ESP publishes are not halved before Redis/bridge.
MQTT_MOTION_COALESCE_MS = config('MQTT_MOTION_COALESCE_MS', default=30, cast=int)
MQTT_DISTANCE_DEDUP_TTL_SEC = config('MQTT_DISTANCE_DEDUP_TTL_SEC', default=90, cast=int)
MQTT_INGEST_HEARTBEAT_TTL_SEC = 60
MQTT_DIAGNOSTICS_DEVICE_TTL_SEC = 7 * 24 * 3600
MQTT_SYS_CACHE_TTL_SEC = 15
MQTT_CREDENTIALS_DIR = Path(
    config('MQTT_CREDENTIALS_DIR', default=str(DATA_DIR / 'mosquitto'))
)
# DEV: ca.pem from generate_mqtt_dev_certs.sh → config/fetch mqtt_ca_pem.
# PROD after LE sync: file absent → ESP uses system trust store.
# Loader: iot.mqtt.ca_pem.load_mqtt_client_ca_pem()
MQTT_CLIENT_CA_FILE = Path(
    config(
        'MQTT_CLIENT_CA_FILE',
        default=str(MQTT_CREDENTIALS_DIR / 'certs' / 'ca.pem'),
    )
)


# Password validation
# https://docs.djangoproject.com/en/5.0/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# Internationalization (i18n) and Localization (l10n)
# https://docs.djangoproject.com/en/5.0/topics/i18n/

LANGUAGE_CODE = 'de'  # Fallback language (default: German)

TIME_ZONE = 'Europe/Berlin'
USE_I18N = True
USE_TZ = True

# Defines the supported languages (German and English)
LANGUAGES = [
    ('en', _('English')),
    ('de', _('Deutsch')),
]

# IMPORTANT: Defines where Django looks for translation files
# Both .po (source) and .mo (compiled) files are in the same directory
LOCALE_PATHS = [
    CODE_DIR / 'locale',  # Quell-Übersetzungen (.po) und kompilierte Übersetzungen (.mo)
]


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/5.0/ref/settings/#static-files

STATIC_URL = 'static/'

# STATIC_ROOT MUST BE AN ABSOLUTE PATH!
STATIC_ROOT = DATA_DIR / 'staticfiles'  # Für Apache

STATICFILES_DIRS = [
    CODE_DIR / 'project_static',  # Quell-Verzeichnis bleibt im Code
]


MEDIA_URL = '/media/'
MEDIA_ROOT = DATA_DIR / 'media'


# Default primary key field type
# https://docs.djangoproject.com/en/5.0/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# MCC CUSTOM SETTINGS
# Timeout for inactivity in minutes (devices go to sleep mode after 5 min)
MCC_SESSION_TIMEOUT_MINUTES = 5

# Scheduled jobs (manage.py run_scheduler — single OS cron tick)
MCC_SCHEDULER_LOCK_PATH = config(
    'MCC_SCHEDULER_LOCK_PATH',
    default=str(DATA_DIR / 'tmp' / 'mcc_scheduler.lock'),
)
MCC_SCHEDULER_CRON_GRACE_SECONDS = config(
    'MCC_SCHEDULER_CRON_GRACE_SECONDS', default=90, cast=int
)
MCC_SCHEDULER_STALE_GRACE_SECONDS = config(
    'MCC_SCHEDULER_STALE_GRACE_SECONDS', default=60, cast=int
)
# History retention: successful scheduler ticks are not stored by default.
MCC_SCHEDULER_RUN_RETENTION_DAYS = config(
    'MCC_SCHEDULER_RUN_RETENTION_DAYS', default=30, cast=int
)
MCC_SCHEDULER_RUN_MAX_PER_JOB = config(
    'MCC_SCHEDULER_RUN_MAX_PER_JOB', default=50, cast=int
)
# run_backup_mcc in Docker: only local pg_dump/SQLite (SSH/rsync via host cron as mccweb).
MCC_BACKUP_CONTAINER_LOCAL_ONLY = config(
    'MCC_BACKUP_CONTAINER_LOCAL_ONLY', default=True, cast=bool
)
# Shell job executables must resolve under one of these roots (defense in depth).
MCC_SCHEDULER_SHELL_ROOTS = [
    BASE_DIR,
    APP_DIR,
    DATA_DIR,
    Path('/data/appl/mcc'),
    Path('/data/var/mcc'),
    Path('/data/games/mcc'),
]

# MCC remote backup (Admin → MccBackupConfig writes this conf for backup_mcc.sh).
# Default under DATA_DIR so the app user (e.g. mccweb) can write without owning /data/appl/mcc.
MCC_BACKUP_CONF_PATH = config(
    'MCC_BACKUP_CONF_PATH',
    default=str(DATA_DIR / 'backup_mcc.conf'),
)

# Version handling - read from version.txt or fallback to git describe
def get_project_version() -> str:
    """
    Get project version from version.txt file or fallback to git describe.
    
    Returns:
        Version string (e.g., "1.0.0" or "v1.0.0-5-gabc1234").
    """
    # Look for version.txt in repository root (parent of mcc-web/)
    repo_root = BASE_DIR.parent
    version_file = repo_root / 'version.txt'
    # Fallback to mcc-web/version.txt for backwards compatibility
    if not version_file.exists():
        version_file = BASE_DIR / 'version.txt'
    if version_file.exists():
        try:
            with open(version_file, 'r', encoding='utf-8') as f:
                version = f.read().strip()
                if version:
                    return version
        except Exception:
            pass
    
    # Fallback to git describe
    import subprocess
    try:
        result = subprocess.run(
            ['git', 'describe', '--tags', '--always', '--dirty'],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=5
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except Exception:
        pass
    
    return 'dev'

PROJECT_VERSION = get_project_version()

# Public project portal (general info, background, links)
PROJECT_PORTAL_URL = config(
    'PROJECT_PORTAL_URL',
    default='https://adfc-tk.de/mycyclingcity',
)

# Kiosk Leaderboard Update Intervals (in seconds)
# These control how often HTMX updates the different components
# Synchronized update intervals - all components update together after cronjob (runs every 60 seconds)
# This ensures Record-Chips, Group-Chips, and Banner-Groups show consistent data from HourlyMetric
MCC_KIOSK_TICKER_UPDATE_INTERVAL = config('MCC_KIOSK_TICKER_UPDATE_INTERVAL', default=60, cast=int)  # Ticker updates every 60 seconds (synchronized with cronjob)
MCC_KIOSK_BANNER_UPDATE_INTERVAL = config('MCC_KIOSK_BANNER_UPDATE_INTERVAL', default=60, cast=int)  # Banner updates every 60 seconds (synchronized with cronjob)
MCC_KIOSK_CONTENT_UPDATE_INTERVAL = config('MCC_KIOSK_CONTENT_UPDATE_INTERVAL', default=60, cast=int)  # Content (tiles) updates every 60 seconds (synchronized with cronjob)
MCC_KIOSK_FOOTER_UPDATE_INTERVAL = config('MCC_KIOSK_FOOTER_UPDATE_INTERVAL', default=60, cast=int)  # Footer updates every 60 seconds (synchronized with cronjob)

# Public ranking: custom date range and chart resolution
RANKING_MAX_CUSTOM_RANGE_DAYS = 366
RANKING_CHART_HOURLY_MAX_HOURS = 48

MCC_MINECRAFT_RCON_HOST = config('MCC_MINECRAFT_RCON_HOST', default='127.0.0.1')
MCC_MINECRAFT_RCON_PORT = config('MCC_MINECRAFT_RCON_PORT', default=25575, cast=int)
MCC_MINECRAFT_RCON_PASSWORD = config('MCC_MINECRAFT_RCON_PASSWORD', default='SECRET')
# Shared file lock for bridge worker + arena motion worker (same RCON port).
MCC_MINECRAFT_RCON_LOCK_PATH = config(
    'MCC_MINECRAFT_RCON_LOCK_PATH',
    default=str(DATA_DIR / 'tmp' / 'mcc-minecraft-rcon.lock'),
)
MCC_MINECRAFT_RCON_LOCK_TIMEOUT = config('MCC_MINECRAFT_RCON_LOCK_TIMEOUT', default=2.0, cast=float)
# Velocity / Velocircon (proxy send: limbo ↔ paper)
MCC_MINECRAFT_VELOCITY_RCON_HOST = config(
    'MCC_MINECRAFT_VELOCITY_RCON_HOST', default='127.0.0.1'
)
MCC_MINECRAFT_VELOCITY_RCON_PORT = config(
    'MCC_MINECRAFT_VELOCITY_RCON_PORT', default=25576, cast=int
)
MCC_MINECRAFT_VELOCITY_RCON_PASSWORD = config(
    'MCC_MINECRAFT_VELOCITY_RCON_PASSWORD', default='SECRET'
)
MCC_MINECRAFT_VELOCITY_PAPER_SERVER = config(
    'MCC_MINECRAFT_VELOCITY_PAPER_SERVER', default='mycyclingcity'
)
MCC_MINECRAFT_VELOCITY_LIMBO_SERVER = config(
    'MCC_MINECRAFT_VELOCITY_LIMBO_SERVER', default='limbo'
)
# Velocity / Limbo install dirs (Admin GUI process control via scripts/minecraft_proxy.sh)
MCC_MINECRAFT_VELOCITY_DIR = config(
    'MCC_MINECRAFT_VELOCITY_DIR', default='/data/games/mcc/proxy'
)
MCC_MINECRAFT_LIMBO_DIR = config(
    'MCC_MINECRAFT_LIMBO_DIR', default='/data/games/mcc/limbo'
)
MCC_MINECRAFT_VELOCITY_PIDFILE = config(
    'MCC_MINECRAFT_VELOCITY_PIDFILE',
    default=str(DATA_DIR / 'tmp' / 'minecraft-velocity.pid'),
)
MCC_MINECRAFT_LIMBO_PIDFILE = config(
    'MCC_MINECRAFT_LIMBO_PIDFILE',
    default=str(DATA_DIR / 'tmp' / 'minecraft-limbo.pid'),
)
MCC_MINECRAFT_VELOCITY_LOG = config(
    'MCC_MINECRAFT_VELOCITY_LOG',
    default=str(DATA_DIR / 'logs' / 'minecraft-velocity.log'),
)
MCC_MINECRAFT_LIMBO_LOG = config(
    'MCC_MINECRAFT_LIMBO_LOG',
    default=str(DATA_DIR / 'logs' / 'minecraft-limbo.log'),
)
# Paper (mc-srv) process control via scripts/minecraft_paper.sh
MCC_MINECRAFT_PAPER_DIR = config(
    'MCC_MINECRAFT_PAPER_DIR', default='/data/games/mcc/mc-srv'
)
# VehiclesPlus vehicle definitions (*.hjson) for Vergabe-Katalog picker.
MCC_MINECRAFT_VEHICLESPLUS_VEHICLES_DIR = config(
    'MCC_MINECRAFT_VEHICLESPLUS_VEHICLES_DIR',
    default=str(Path(MCC_MINECRAFT_PAPER_DIR) / 'plugins' / 'VehiclesPlus' / 'vehicles'),
)
# Resource packs for VehiclesPlus (Python http.server / media)
MCC_MINECRAFT_RESOURCE_PACKS_DIR = config(
    'MCC_MINECRAFT_RESOURCE_PACKS_DIR',
    default=str(DATA_DIR / 'media' / 'mc-packs'),
)
MCC_MINECRAFT_RESOURCE_PACK_HTTP_BASE = config(
    'MCC_MINECRAFT_RESOURCE_PACK_HTTP_BASE',
    default='http://192.168.90.14:8000',
)
MCC_MINECRAFT_RESOURCE_PACK_DEFAULT_SOURCE = config(
    'MCC_MINECRAFT_RESOURCE_PACK_DEFAULT_SOURCE',
    default='VPExample-v3-1.21.7-1.21.8_MCC.zip',
)
MCC_MINECRAFT_PAPER_PIDFILE = config(
    'MCC_MINECRAFT_PAPER_PIDFILE',
    default=str(DATA_DIR / 'tmp' / 'minecraft-paper.pid'),
)
MCC_MINECRAFT_PAPER_LOG = config(
    'MCC_MINECRAFT_PAPER_LOG',
    default=str(DATA_DIR / 'logs' / 'minecraft-paper.log'),
)
# Substring matched in Java cmdline for status/stop — must match -jar argument.
MCC_MINECRAFT_PAPER_JAR_MATCH = config(
    'MCC_MINECRAFT_PAPER_JAR_MATCH', default='paper.jar'
)
MCC_MINECRAFT_PAPER_JAR_NAME = config(
    'MCC_MINECRAFT_PAPER_JAR_NAME', default='paper.jar'
)
MCC_MINECRAFT_PAPER_STOP_WAIT = config(
    'MCC_MINECRAFT_PAPER_STOP_WAIT', default=90, cast=int
)
# Paper overworld folder / Chunky world name (server.properties level-name)
MCC_MINECRAFT_PAPER_WORLD = config(
    'MCC_MINECRAFT_PAPER_WORLD', default='MyCyclingCity'
)
# Default vertical span for new WorldGuard protected regions (inclusive block Y).
# Matches modern overworld build limits (−64 … 320); override only if the world differs.
MCC_MINECRAFT_WORLD_MIN_Y = config('MCC_MINECRAFT_WORLD_MIN_Y', default=-64, cast=int)
MCC_MINECRAFT_WORLD_MAX_Y = config('MCC_MINECRAFT_WORLD_MAX_Y', default=320, cast=int)
# Session auth: online = Velocity send + Microsoft login; authme = legacy forcelogin
MCC_MINECRAFT_SESSION_AUTH_MODE = config(
    'MCC_MINECRAFT_SESSION_AUTH_MODE', default='online'
)
# Paper overworld root for Auth-Failover playerdata copy (UUID files).
MCC_MINECRAFT_PAPER_WORLD_ROOT = config(
    'MCC_MINECRAFT_PAPER_WORLD_ROOT',
    default='/data/games/mcc/mc-srv/MyCyclingCity',
)
MCC_MINECRAFT_FAILOVER_BACKUP_ROOT = config(
    'MCC_MINECRAFT_FAILOVER_BACKUP_ROOT',
    default='/data/var/mcc/failover-backups',
)
# After Start, ignore missing Paper presence briefly (Velocity send / world join / mouse focus)
MCC_MINECRAFT_SESSION_PRESENCE_GRACE_SECONDS = config(
    'MCC_MINECRAFT_SESSION_PRESENCE_GRACE_SECONDS', default=60, cast=float
)
# VeloArena motion (Phase 1): lane TOML + JSON control state for operator GUI ↔ worker.
MCC_MINECRAFT_ARENA_RACE_CONFIG = config('MCC_MINECRAFT_ARENA_RACE_CONFIG', default='')
# Arena race defaults (operator may change per event; stored in arena state JSON).
# Modes: laps | velos | dual
MCC_MINECRAFT_ARENA_DEFAULT_RACE_MODE = config(
    'MCC_MINECRAFT_ARENA_DEFAULT_RACE_MODE', default='dual'
)
# Luanti Velo-Arena race defaults (also on LuantiArenaMotionSettings).
MCC_LUANTI_ARENA_DEFAULT_RACE_MODE = config(
    'MCC_LUANTI_ARENA_DEFAULT_RACE_MODE', default='dual'
)
MCC_LUANTI_ARENA_DEFAULT_TARGET_LAPS = config(
    'MCC_LUANTI_ARENA_DEFAULT_TARGET_LAPS', default=5, cast=int
)
MCC_LUANTI_ARENA_DEFAULT_TIME_LIMIT_SECONDS = config(
    'MCC_LUANTI_ARENA_DEFAULT_TIME_LIMIT_SECONDS', default=300, cast=int
)
MCC_LUANTI_ARENA_STATE_PATH = config(
    'MCC_LUANTI_ARENA_STATE_PATH',
    default=str(DATA_DIR / 'tmp' / 'luanti_arena_race_state.json'),
)
MCC_MINECRAFT_ARENA_DEFAULT_TARGET_LAPS = config(
    'MCC_MINECRAFT_ARENA_DEFAULT_TARGET_LAPS', default=5, cast=int
)
# Fallback when Integration has no DB value yet; Integration field is the operator knob.
MCC_MINECRAFT_ARENA_DEFAULT_TIME_LIMIT_SECONDS = config(
    'MCC_MINECRAFT_ARENA_DEFAULT_TIME_LIMIT_SECONDS', default=300, cast=int
)
# How long a device session stays "active" for Arena auto-assign (seconds).
MCC_MINECRAFT_ARENA_ACTIVE_SESSION_SECONDS = config(
    'MCC_MINECRAFT_ARENA_ACTIVE_SESSION_SECONDS', default=180, cast=int
)
MCC_MINECRAFT_ARENA_STATE_PATH = config(
    'MCC_MINECRAFT_ARENA_STATE_PATH',
    default=str(DATA_DIR / 'tmp' / 'arena_race_state.json'),
)
# Floating minecart labels: name_only (spectator HUD carries status) or full (legacy).
MCC_MINECRAFT_ARENA_CART_LABEL_MODE = config(
    'MCC_MINECRAFT_ARENA_CART_LABEL_MODE', default='name_only'
)
MCC_MINECRAFT_ARENA_LIVE_HUD_ENABLED = config(
    'MCC_MINECRAFT_ARENA_LIVE_HUD_ENABLED', default=True, cast=bool
)
MCC_MINECRAFT_ARENA_LIVE_OBJECTIVE = config(
    'MCC_MINECRAFT_ARENA_LIVE_OBJECTIVE', default='ArenaLive'
)
MCC_MINECRAFT_ARENA_LIVE_HUD_INTERVAL_S = config(
    'MCC_MINECRAFT_ARENA_LIVE_HUD_INTERVAL_S', default=1.0, cast=float
)
MCC_MINECRAFT_ARENA_LIVE_HUD_POLL_S = config(
    'MCC_MINECRAFT_ARENA_LIVE_HUD_POLL_S', default=0.5, cast=float
)
MCC_MINECRAFT_ARENA_BOSSBAR_ENABLED = config(
    'MCC_MINECRAFT_ARENA_BOSSBAR_ENABLED', default=True, cast=bool
)
MCC_MINECRAFT_ARENA_BOSSBAR_ID = config(
    'MCC_MINECRAFT_ARENA_BOSSBAR_ID', default='mcc:arena_live'
)
# Cap IoT/API-Live pulse interval for arena motion (devices may report 60s).
MCC_MINECRAFT_ARENA_MAX_PULSE_INTERVAL_S = config(
    'MCC_MINECRAFT_ARENA_MAX_PULSE_INTERVAL_S', default=5.0, cast=float
)
MCC_MINECRAFT_SCOREBOARD_COINS_TOTAL = config('MCC_MINECRAFT_SCOREBOARD_COINS_TOTAL', default='player_coins_total')  # deprecated
MCC_MINECRAFT_SCOREBOARD_COINS_SPENDABLE = config('MCC_MINECRAFT_SCOREBOARD_COINS_SPENDABLE', default='player_coins_spendable')  # deprecated
MCC_MINECRAFT_SCOREBOARD_GROUP_VELOS_TOTAL = config('MCC_MINECRAFT_SCOREBOARD_GROUP_VELOS_TOTAL', default='group_velos_total')  # deprecated
MCC_MINECRAFT_SCOREBOARD_GROUP_VELOS_SPENDABLE = config(
    'MCC_MINECRAFT_SCOREBOARD_GROUP_VELOS_SPENDABLE', default='group_velos_spendable'
)  # deprecated alias
MCC_MINECRAFT_SCOREBOARD_TEAM_SPENDABLE = config(
    'MCC_MINECRAFT_SCOREBOARD_TEAM_SPENDABLE', default='team_velos_spendable'
)
MCC_MINECRAFT_SCOREBOARD_TEAM_DISPLAY_NAME_DEFAULT = config(
    'MCC_MINECRAFT_SCOREBOARD_TEAM_DISPLAY_NAME_DEFAULT', default='Velo-Arena'
)
# Legacy default; when sidebar is enabled, Velos are shown via Bau team slot instead.
MCC_MINECRAFT_SCOREBOARD_DISPLAY_SLOT = config(
    'MCC_MINECRAFT_SCOREBOARD_DISPLAY_SLOT', default='sidebar'
)
# Vanilla scoreboard teams used only to scope who sees the existing Velos sidebar
# (no second objective). Bau → sees Velos; Arena/Reporter → no sidebar.
MCC_MINECRAFT_SCOREBOARD_BUILDER_TEAM = config(
    'MCC_MINECRAFT_SCOREBOARD_BUILDER_TEAM', default='mcc_bau'
)
MCC_MINECRAFT_SCOREBOARD_BUILDER_COLOR = config(
    'MCC_MINECRAFT_SCOREBOARD_BUILDER_COLOR', default='blue'
)
MCC_MINECRAFT_SCOREBOARD_ARENA_TEAM = config(
    'MCC_MINECRAFT_SCOREBOARD_ARENA_TEAM', default='mcc_arena'
)
MCC_MINECRAFT_SCOREBOARD_ARENA_COLOR = config(
    'MCC_MINECRAFT_SCOREBOARD_ARENA_COLOR', default='gray'
)
MCC_MINECRAFT_WORKER_POLL_INTERVAL = config('MCC_MINECRAFT_WORKER_POLL_INTERVAL', default=1, cast=int)  # Deprecated: Only used as fallback
# Deprecated: blind fallback sleep removed (dropped socket notifies). Kept for env compatibility.
MCC_MINECRAFT_WORKER_FALLBACK_POLL_INTERVAL = config('MCC_MINECRAFT_WORKER_FALLBACK_POLL_INTERVAL', default=30, cast=int)
# Idle wait on Unix notify socket; on timeout the worker re-polls the outbox then listens again.
MCC_MINECRAFT_WORKER_SOCKET_TIMEOUT = config('MCC_MINECRAFT_WORKER_SOCKET_TIMEOUT', default=5.0, cast=float)
MCC_MINECRAFT_RCON_HEALTH_INTERVAL = config('MCC_MINECRAFT_RCON_HEALTH_INTERVAL', default=30, cast=int)
MCC_MINECRAFT_SNAPSHOT_INTERVAL = config('MCC_MINECRAFT_SNAPSHOT_INTERVAL', default=60, cast=int)
MCC_MINECRAFT_SNAPSHOT_UPDATE_DB_SPENDABLE = config('MCC_MINECRAFT_SNAPSHOT_UPDATE_DB_SPENDABLE', default=True, cast=bool)
MCC_MINECRAFT_OUTBOX_DONE_TTL_DAYS = config('MCC_MINECRAFT_OUTBOX_DONE_TTL_DAYS', default=7, cast=int)
MCC_MINECRAFT_OUTBOX_FAILED_TTL_DAYS = config('MCC_MINECRAFT_OUTBOX_FAILED_TTL_DAYS', default=30, cast=int)
MCC_MINECRAFT_OUTBOX_MAX_EVENTS = config('MCC_MINECRAFT_OUTBOX_MAX_EVENTS', default=50000, cast=int)
# Backoff before retrying a pending outbox event after a transient RCON/Minecraft failure
MCC_MINECRAFT_OUTBOX_RETRY_BACKOFF_SECONDS = config(
    'MCC_MINECRAFT_OUTBOX_RETRY_BACKOFF_SECONDS', default=5, cast=int
)
MCC_MINECRAFT_WS_ENABLED = config('MCC_MINECRAFT_WS_ENABLED', default=False, cast=bool)
MCC_MINECRAFT_WS_SHARED_SECRET = config('MCC_MINECRAFT_WS_SHARED_SECRET', default='SECRET')
MCC_MINECRAFT_WS_ALLOWED_SERVER_IDS = config('MCC_MINECRAFT_WS_ALLOWED_SERVER_IDS', default='', cast=Csv())
MCC_MINECRAFT_WS_BIND_HOST = config('MCC_MINECRAFT_WS_BIND_HOST', default='0.0.0.0')
MCC_MINECRAFT_WS_PORT = config('MCC_MINECRAFT_WS_PORT', default=8002, cast=int)
MCC_MINECRAFT_WS_PUBLIC_HOST = config('MCC_MINECRAFT_WS_PUBLIC_HOST', default='')

# Luanti bridge (HTTP + optional WebSocket)
MCC_LUANTI_WS_ENABLED = config('MCC_LUANTI_WS_ENABLED', default=False, cast=bool)
MCC_LUANTI_WS_PORT = config('MCC_LUANTI_WS_PORT', default=8002, cast=int)
MCC_LUANTI_WS_PUBLIC_HOST = config('MCC_LUANTI_WS_PUBLIC_HOST', default='')
MCC_LUANTI_WS_CMD_QUEUE_DIR = config(
    'MCC_LUANTI_WS_CMD_QUEUE_DIR',
    default=str(DATA_DIR / 'tmp' / 'luanti-ws-queue'),
)
# Match ESP steer publish (~25–40 Hz); HUD feels laggy if bridge caps lower.
LUANTI_MOTION_MAX_HZ = config('LUANTI_MOTION_MAX_HZ', default=40, cast=int)
LUANTI_MOTION_STALE_MS = config('LUANTI_MOTION_STALE_MS', default=800, cast=int)
MCC_LUANTI_HTTP_SHARED_SECRET = config('MCC_LUANTI_HTTP_SHARED_SECRET', default='SECRET')
MCC_LUANTI_ALLOWED_SERVER_IDS = config('MCC_LUANTI_ALLOWED_SERVER_IDS', default='', cast=Csv())
MCC_LUANTI_DEFAULT_SESSION_MINUTES = config('MCC_LUANTI_DEFAULT_SESSION_MINUTES', default=45, cast=int)
MCC_LUANTI_CLIENT_ADDRESS = config('MCC_LUANTI_CLIENT_ADDRESS', default='127.0.0.1')
MCC_LUANTI_CLIENT_PORT = config('MCC_LUANTI_CLIENT_PORT', default=30000, cast=int)
MCC_LUANTI_SERVER_DIR = config(
    'MCC_LUANTI_SERVER_DIR',
    default='/data/games/mcc/luanti',
)
MCC_LUANTI_SERVER_PIDFILE = config(
    'MCC_LUANTI_SERVER_PIDFILE',
    default=str(DATA_DIR / 'tmp' / 'luanti-server.pid'),
)
MCC_LUANTI_SERVER_LOG = config(
    'MCC_LUANTI_SERVER_LOG',
    default=str(DATA_DIR / 'logs' / 'luanti-server.log'),
)
MCC_LUANTI_WORLD = config('MCC_LUANTI_WORLD', default='mycyclingcity')
MCC_LUANTI_CONFIG = config(
    'MCC_LUANTI_CONFIG',
    default=str(Path(MCC_LUANTI_SERVER_DIR) / 'minetest.conf'),
)
MCC_LUANTI_BIN_NAME = config('MCC_LUANTI_BIN_NAME', default='luantiserver')
MCC_LUANTI_STOP_WAIT = config('MCC_LUANTI_STOP_WAIT', default=30, cast=int)
# Luanti Admin start/stop: host script, or compose_host (chroot on host from web container).
MCC_LUANTI_CONTROL_BACKEND = config('MCC_LUANTI_CONTROL_BACKEND', default='auto')
MCC_LUANTI_HOST_MCC_WEB = config(
    'MCC_LUANTI_HOST_MCC_WEB',
    default='/data/appl/mcc/mcc-web' if str(DATA_DIR) == '/data/var/mcc' else '',
)
MCC_LUANTI_CHROOT_IMAGE = config('MCC_LUANTI_CHROOT_IMAGE', default='debian:bookworm-slim')
MCC_LUANTI_DOCKER_PRIVILEGED = config('MCC_LUANTI_DOCKER_PRIVILEGED', default=True, cast=bool)
# Host account for Luanti Control via compose chroot (runuser). Empty: use process env / getpass (mcc-docker sets id -un).
MCC_LUANTI_HOST_RUN_USER = config('MCC_LUANTI_HOST_RUN_USER', default='')
# On session start, push this city preset (DB-editable; default Tag/daytime world state).
MCC_LUANTI_SESSION_BOOTSTRAP_ENABLED = config(
    'MCC_LUANTI_SESSION_BOOTSTRAP_ENABLED', default=True, cast=bool
)
MCC_LUANTI_SESSION_BOOTSTRAP_PRESET_SLUG = config(
    'MCC_LUANTI_SESSION_BOOTSTRAP_PRESET_SLUG', default='session-bootstrap'
)
# Heartbeat reconcile: do not end sessions younger than this (freigabe vs. player list lag).
LUANTI_SESSION_RECONCILE_GRACE_SECONDS = config(
    'LUANTI_SESSION_RECONCILE_GRACE_SECONDS', default=45, cast=int
)
# Max items per server-side bulk add from registry (Shop Ops mod/filter bulk).
LUANTI_SHOP_BULK_MOD_MAX = config('LUANTI_SHOP_BULK_MOD_MAX', default=500, cast=int)

# Luanti hologram planning mode (defaults in code; .env override optional)
LUANTI_PLAN_AUTO_CONVERT_ENABLED = True
LUANTI_PLAN_AUTO_CONVERT_MAX_BLOCKS_PER_TICK = 2
LUANTI_PLAN_LIVE_CONVERT_MAX_BLOCKS_PER_TICK = 8
LUANTI_PLAN_LIVE_CONVERT_MAX_BLOCKS_PER_EARN = 8
LUANTI_PLAN_LIVE_CONVERT_MIN_BLOCKS_PER_EARN = 1
LUANTI_PLAN_AUTO_CONVERT_ORDER = "y_asc"
LUANTI_PLAN_HUD_SUMMARY_SECONDS = 8
LUANTI_PLAN_FUNDING_DEBIT_ORDER = "explicit_groups_then_top"
# Manual convert: debit session shop wallet before plan pool; purchase credit on actor only
# when the full block price came from that wallet alone (see plan.materialize_blocks).
LUANTI_PLAN_CONVERT_ACTOR_WALLET_FIRST = True
# Plan funding groups per protected region (admin checkboxes + shop convert pool UI).
LUANTI_PLAN_FUNDING_GROUPS_MAX = 10
LUANTI_PLAN_FX_ENABLED = True
LUANTI_PLAN_CONVERT_LAYER_DELAY = 0.35
LUANTI_PLAN_CONVERT_BLOCK_DELAY = 0.0
LUANTI_PLAN_LIVE_CONVERT_LAYER_DELAY = 0.1
LUANTI_PLAN_LIVE_CONVERT_BLOCK_DELAY = 0.0
LUANTI_PLAN_LIVE_CONVERT_FX_STAGGER = True
LUANTI_PLAN_AUTO_REQUIRE_SPECTATOR = False
LUANTI_PLAN_CLEAR_MAX_BATCH = 512
LUANTI_PLAN_CLEAR_DEFAULT_BATCH = 32
# Mod tree for shop label import (*.de.tr under …/mods/**/locale/).
MCC_LUANTI_LOCALE_ROOT = config(
    'MCC_LUANTI_LOCALE_ROOT',
    default=str(Path(MCC_LUANTI_SERVER_DIR) / 'games' / 'mycyclingcity' / 'mods'),
)
MCC_LUANTI_GAME_MODS_DIR = config(
    'MCC_LUANTI_GAME_MODS_DIR',
    default=str(Path(MCC_LUANTI_SERVER_DIR) / 'games' / 'mycyclingcity' / 'mods'),
)
MCC_CONTENTDB_BASE_URL = 'https://content.luanti.org'
MCC_LUANTI_ENGINE_VERSION = '5.8'
MCC_CONTENTDB_HIDE_FLAGS = ('nonfree',)
MCC_CONTENTDB_MAX_DOWNLOAD_BYTES = 32 * 1024 * 1024
# Manifest/MCC builtin mods: dependency satisfied when on disk (no load_mod_* in world.mt).
MCC_LUANTI_MOD_BUILTIN_ALWAYS_ACTIVE: tuple[str, ...] = ()
MCC_MINECRAFT_LP_SYNC_ENABLED = config('MCC_MINECRAFT_LP_SYNC_ENABLED', default=False, cast=bool)
MCC_MINECRAFT_LP_GROUP_PREFIX = config('MCC_MINECRAFT_LP_GROUP_PREFIX', default='team_')
MCC_MINECRAFT_ESGUI_SHOPS_DIR = config('MCC_MINECRAFT_ESGUI_SHOPS_DIR', default='')
MCC_MINECRAFT_ESGUI_SECTIONS_DIR = config('MCC_MINECRAFT_ESGUI_SECTIONS_DIR', default='')

# Minecraft play / builder session control (AuthMe + RCON)
MCC_MINECRAFT_PLAYER_SESSION_MINUTES = config('MCC_MINECRAFT_PLAYER_SESSION_MINUTES', default=15, cast=int)
MCC_MINECRAFT_BUILDER_SESSION_MINUTES = config('MCC_MINECRAFT_BUILDER_SESSION_MINUTES', default=90, cast=int)
MCC_MINECRAFT_SESSION_ADD_MINUTES = config('MCC_MINECRAFT_SESSION_ADD_MINUTES', default=15, cast=int)
MCC_MINECRAFT_PLAYER_START_EMERALDS = config('MCC_MINECRAFT_PLAYER_START_EMERALDS', default=4, cast=int)
MCC_MINECRAFT_SESSION_WORKER_INTERVAL = config(
    'MCC_MINECRAFT_SESSION_WORKER_INTERVAL', default=5, cast=int
)
MCC_MINECRAFT_LOBBY_X = config('MCC_MINECRAFT_LOBBY_X', default=0, cast=float)
MCC_MINECRAFT_LOBBY_Y = config('MCC_MINECRAFT_LOBBY_Y', default=64, cast=float)
MCC_MINECRAFT_LOBBY_Z = config('MCC_MINECRAFT_LOBBY_Z', default=0, cast=float)
# Shared AuthMe password when creating play accounts via Admin (authme register)
MCC_MINECRAFT_PLAY_ACCOUNT_PASSWORD = config('MCC_MINECRAFT_PLAY_ACCOUNT_PASSWORD', default='')
# Builder AuthMe password; falls back to play password when empty
MCC_MINECRAFT_BUILDER_ACCOUNT_PASSWORD = config('MCC_MINECRAFT_BUILDER_ACCOUNT_PASSWORD', default='')
# Auto-run bootstrap preset when a builder session starts (then force adventure)
MCC_MINECRAFT_BUILDER_SESSION_BOOTSTRAP_ENABLED = config(
    'MCC_MINECRAFT_BUILDER_SESSION_BOOTSTRAP_ENABLED', default=True, cast=bool
)
MCC_MINECRAFT_BUILDER_BOOTSTRAP_PRESET_SLUG = config(
    'MCC_MINECRAFT_BUILDER_BOOTSTRAP_PRESET_SLUG', default='builder-session-bootstrap'
)
# Auto-run bootstrap preset when a player session starts (then force adventure)
MCC_MINECRAFT_PLAYER_SESSION_BOOTSTRAP_ENABLED = config(
    'MCC_MINECRAFT_PLAYER_SESSION_BOOTSTRAP_ENABLED', default=True, cast=bool
)
MCC_MINECRAFT_PLAYER_BOOTSTRAP_PRESET_SLUG = config(
    'MCC_MINECRAFT_PLAYER_BOOTSTRAP_PRESET_SLUG', default='player-session-bootstrap'
)
# After Velocity send / AuthMe forcelogin, wait for player on Paper (mouse focus lag)
MCC_MINECRAFT_SESSION_LOGIN_WAIT_SECONDS = config(
    'MCC_MINECRAFT_SESSION_LOGIN_WAIT_SECONDS', default=45, cast=float
)
# Short wait during Freigabe HTTP request; longer retries happen via pending bootstrap
MCC_MINECRAFT_SESSION_LOGIN_QUICK_WAIT_SECONDS = config(
    'MCC_MINECRAFT_SESSION_LOGIN_QUICK_WAIT_SECONDS', default=0.5, cast=float
)
MCC_MINECRAFT_SESSION_LOGIN_POLL_SECONDS = config(
    'MCC_MINECRAFT_SESSION_LOGIN_POLL_SECONDS', default=0.25, cast=float
)
# Dashboard tile poll while a player is still in the Velocity limbo waiting room
MCC_MINECRAFT_PROXY_PRESENCE_POLL_FAST_SECONDS = config(
    'MCC_MINECRAFT_PROXY_PRESENCE_POLL_FAST_SECONDS', default=2, cast=int
)

if _CHANNELS_AVAILABLE:
    if REDIS_URL:
        CHANNEL_LAYERS = {
            'default': {
                'BACKEND': 'channels_redis.core.RedisChannelLayer',
                'CONFIG': {'hosts': [REDIS_URL]},
            },
        }
    else:
        CHANNEL_LAYERS = {
            'default': {
                'BACKEND': 'channels.layers.InMemoryChannelLayer',
            },
        }
MCC_APP_API_KEY = config('MCC_APP_API_KEY', default='MCC-APP-API-KEY-SECRET')
# Must point to the location where the file actually exists (e.g., static/game/sound/)
MCC_GAME_SOUND = BASE_DIR / 'game' / 'static' / 'game' / 'sound' / 'bonus-sound-with-bell.mp3'
MCC_LOGO_LEFT = 'game/images/MCC-Button-v3-300x300.png'
MCC_LOGO_RIGHT = 'game/images/MCC-Button-v2-300x300.png'
MCC_WINNER_PHOTO = 'game/images/MCC-Button-v3-300x300.png'

# Ensure logs directory exists
LOGS_DIR = DATA_DIR / 'logs'
LOGS_DIR.mkdir(parents=True, exist_ok=True)

# Admin server control: host (mcc-web.sh) or compose (docker compose). auto = compose in container.
MCC_SERVER_CONTROL_BACKEND = config('MCC_SERVER_CONTROL_BACKEND', default='auto')
MCC_DOCKER_COMPOSE_DIR = Path(
    config('MCC_DOCKER_COMPOSE_DIR', default=str(BASE_DIR))
)
MCC_DOCKER_BIN = config('MCC_DOCKER_BIN', default='docker')
MCC_DOCKER_COMPOSE_SERVICES = config(
    'MCC_DOCKER_COMPOSE_SERVICES',
    default='web,asgi,mosquitto,mqtt_ingest',
    cast=Csv(),
)
# Admin Server Control overview (display only; restart uses MCC_DOCKER_COMPOSE_SERVICES).
MCC_DOCKER_STATUS_SERVICES = config(
    'MCC_DOCKER_STATUS_SERVICES',
    default='postgres,redis,web,asgi,mosquitto,mqtt_ingest,luanti-host',
    cast=Csv(),
)

# Health Check API Configuration
# API keys for external monitoring systems (Nagios, etc.)
# Can be a single key or comma-separated list
# Set in .env file: HEALTH_CHECK_API_KEYS=key1,key2,key3
# Or as single key: HEALTH_CHECK_API_KEYS=your-secret-api-key
HEALTH_CHECK_API_KEYS = config('HEALTH_CHECK_API_KEYS', default='', cast=Csv())

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {process:d} {thread:d} {message}',
            'style': '{',
        },
        'simple': {
            # The format you will see in the log
            'format': '[{levelname}] {asctime} {name}: {message}',
            'style': '{',
        },
    },
    'handlers': {
        # App-specific file handlers - each app writes to its own log file
        'api_file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': str(LOGS_DIR / 'api.log'),
            'maxBytes': 50 * 1024 * 1024,  # 50 MB
            'backupCount': 10,
            'formatter': 'verbose',
            'level': 'DEBUG',  # Handler level is DEBUG to receive all logs that pass logger level
        },
        'mgmt_file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': str(LOGS_DIR / 'mgmt.log'),
            'maxBytes': 50 * 1024 * 1024,  # 50 MB
            'backupCount': 10,
            'formatter': 'verbose',
            'level': 'DEBUG',  # Handler level is DEBUG to receive all logs that pass logger level
        },
        'iot_file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': str(LOGS_DIR / 'iot.log'),
            'maxBytes': 50 * 1024 * 1024,  # 50 MB
            'backupCount': 10,
            'formatter': 'verbose',
            'level': 'DEBUG',  # Handler level is DEBUG to receive all logs that pass logger level
        },
        'kiosk_file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': str(LOGS_DIR / 'kiosk.log'),
            'maxBytes': 50 * 1024 * 1024,  # 50 MB
            'backupCount': 10,
            'formatter': 'verbose',
            'level': 'DEBUG',  # Handler level is DEBUG to receive all logs that pass logger level
        },
        'minecraft_file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': str(LOGS_DIR / 'minecraft.log'),
            'maxBytes': 50 * 1024 * 1024,  # 50 MB
            'backupCount': 10,
            'formatter': 'verbose',
            'level': 'DEBUG',
        },
        'luanti_file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': str(LOGS_DIR / 'luanti.log'),
            'maxBytes': 50 * 1024 * 1024,
            'backupCount': 10,
            'formatter': 'verbose',
            'level': 'DEBUG',
        },
        'game_file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': str(LOGS_DIR / 'game.log'),
            'maxBytes': 50 * 1024 * 1024,  # 50 MB
            'backupCount': 10,
            'formatter': 'verbose',
            'level': 'DEBUG',  # Handler level is DEBUG to receive all logs that pass logger level
        },
        'map_file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': str(LOGS_DIR / 'map.log'),
            'maxBytes': 50 * 1024 * 1024,  # 50 MB
            'backupCount': 10,
            'formatter': 'verbose',
            'level': 'DEBUG',  # Handler level is DEBUG to receive all logs that pass logger level
        },
        'leaderboard_file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': str(LOGS_DIR / 'leaderboard.log'),
            'maxBytes': 50 * 1024 * 1024,  # 50 MB
            'backupCount': 10,
            'formatter': 'verbose',
            'level': 'DEBUG',  # Handler level is DEBUG to receive all logs that pass logger level
        },
        # Django framework logs (only WARNING and above)
        'django_file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': str(LOGS_DIR / 'django.log'),
            'maxBytes': 10 * 1024 * 1024,  # 10 MB
            'backupCount': 5,
            'formatter': 'verbose',
            'level': 'WARNING',
        },
    },
    'root': {
        # Root logger only handles Django framework logs and critical errors
        # NOT application logs - they go to their own files
        'handlers': ['django_file'],
        'level': 'WARNING',  # Only WARNING and above reach root logger (not DEBUG/INFO)
    },
    'loggers': {
        # Django framework logger - only WARNING and above
        'django': {
            'handlers': ['django_file'],
            'level': 'WARNING',
            'propagate': False,  # Don't propagate to root - handled separately
        },
        # API application logger - writes to api.log
        'api': {
            'handlers': ['api_file'],
            'level': 'INFO',  # Log INFO and above
            'propagate': False,  # CRITICAL: Don't propagate to root - prevents Gunicorn output
        },
        # Management application logger - writes to mgmt.log
        'mgmt': {
            'handlers': ['mgmt_file'],
            'level': 'INFO',  # Log INFO and above
            'propagate': False,  # CRITICAL: Don't propagate to root - prevents Gunicorn output
        },
        # Config application logger (includes middleware) - writes to mgmt.log
        'config': {
            'handlers': ['mgmt_file'],
            'level': 'DEBUG',  # Log DEBUG and above (for middleware debugging)
            'propagate': False,  # CRITICAL: Don't propagate to root - prevents Gunicorn output
        },
        # IoT application logger - writes to iot.log
        'iot': {
            'handlers': ['iot_file'],
            'level': 'INFO',  # Log INFO and above
            'propagate': False,  # CRITICAL: Don't propagate to root - prevents Gunicorn output
        },
        # Kiosk application logger - writes to kiosk.log
        'kiosk': {
            'handlers': ['kiosk_file'],
            'level': 'INFO',  # Log INFO and above
            'propagate': False,  # CRITICAL: Don't propagate to root - prevents Gunicorn output
        },
        'minecraft': {
            'handlers': ['minecraft_file'],
            'level': 'INFO',
            'propagate': False,
        },
        'luanti': {
            'handlers': ['luanti_file'],
            'level': 'INFO',
            'propagate': False,
        },
        # Game application logger - writes to game.log
        'game': {
            'handlers': ['game_file'],
            'level': 'INFO',  # Log INFO and above
            'propagate': False,  # CRITICAL: Don't propagate to root - prevents Gunicorn output
        },
        # Map application logger - writes to map.log
        'map': {
            'handlers': ['map_file'],
            'level': 'INFO',  # Log INFO and above
            'propagate': False,  # CRITICAL: Don't propagate to root - prevents Gunicorn output
        },
        # Leaderboard application logger - writes to leaderboard.log
        'leaderboard': {
            'handlers': ['leaderboard_file'],
            'level': 'INFO',  # Log INFO and above
            'propagate': False,  # CRITICAL: Don't propagate to root - prevents Gunicorn output
        },
    }
}
