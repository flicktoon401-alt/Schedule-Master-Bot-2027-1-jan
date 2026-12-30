import os
from urllib.parse import urlsplit
from dotenv import load_dotenv
load_dotenv()

_REQUIRED = ("MASTER_BOT_TOKEN", "SUPABASE_URL", "SUPABASE_KEY", "ENCRYPT_KEY")
_missing = [name for name in _REQUIRED if not os.getenv(name, "").strip()]
if _missing:
    raise RuntimeError("Missing service variables: " + ", ".join(_missing))


def public_url(env):
    """Resolve one HTTPS origin for both clone webhooks and Mini App buttons."""
    url = (env.get("BASE_URL") or "").strip()
    if not url:
        domain = (env.get("RAILWAY_PUBLIC_DOMAIN") or "").strip()
        if domain:
            url = domain if "://" in domain else "https://" + domain
        elif not env.get("RAILWAY_SERVICE_ID"):
            url = (env.get("RENDER_EXTERNAL_URL") or "").strip()
    if not url:
        raise RuntimeError(
            "No public domain. Railway: Settings > Networking > Generate Domain, then redeploy. "
            "Alternatively set BASE_URL to this service's public HTTPS origin."
        )
    url = url.rstrip("/")
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.path or parts.query
            or parts.fragment or parts.username is not None or parts.password is not None
            or parts.hostname.endswith(".railway.internal")
            or any(c.isspace() or c in "\\?#" for c in url)):
        raise RuntimeError("Use a public HTTPS root domain without a path for the bot URL.")
    if parts.port not in (None, 443):
        raise RuntimeError("Use the external HTTPS domain without an internal service port.")
    return "https://" + parts.netloc


MASTER_TOKEN = os.environ["MASTER_BOT_TOKEN"]
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]          # service_role key
ENCRYPT_KEY = os.environ["ENCRYPT_KEY"]            # Fernet key: bot tokens DB me encrypted rehte hain
TZ = os.getenv("TZ_NAME", "Asia/Kolkata")
MAX_BOTS = int(os.getenv("MAX_BOTS_PER_USER", "3"))
MAX_TARGETS = int(os.getenv("MAX_TARGETS_PER_BOT", "10"))
BASE_URL = public_url(os.environ)

# NOTE: MAX_BOTS is only the default - Admin Panel -> Settings (table app_settings) overrides it at runtime.

# Optional: Premium user account that posts premium emoji into channels (see userpost.py / README)
API_ID = os.getenv("API_ID", "")
API_HASH = os.getenv("API_HASH", "")
PREMIUM_SESSION = os.getenv("PREMIUM_SESSION", "")
