"""Local .env persistence for OKX Demo credentials (never exposed in plaintext)."""

from pathlib import Path
from threading import Lock
import os

from dotenv import dotenv_values, set_key, unset_key

from okx_reader import DemoCredentials, SITES


ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / ".env"
DEFAULT_SITE = next(iter(SITES))
ENV_KEYS = ("OKX_SITE", "OKX_API_KEY", "OKX_SECRET", "OKX_PASSPHRASE")
_LOCK = Lock()


def _read_env_map() -> dict[str, str]:
    values: dict[str, str] = {}
    if ENV_PATH.exists():
        raw = dotenv_values(ENV_PATH)
        for key, val in raw.items():
            if val is not None:
                values[key] = val.strip()
    for key in ENV_KEYS:
        if key not in values and os.environ.get(key):
            values[key] = os.environ[key].strip()
    return values


def load_site_and_credentials() -> tuple[str, DemoCredentials | None]:
    with _LOCK:
        data = _read_env_map()
    site = data.get("OKX_SITE", DEFAULT_SITE)
    if site not in SITES:
        site = DEFAULT_SITE
    api_key = data.get("OKX_API_KEY", "")
    secret = data.get("OKX_SECRET", "")
    passphrase = data.get("OKX_PASSPHRASE", "")
    if api_key and secret and passphrase:
        return site, DemoCredentials(key=api_key, secret=secret, passphrase=passphrase)
    return site, None


def save_credentials(site: str, key: str, secret: str, passphrase: str) -> None:
    if site not in SITES:
        raise ValueError("不支持的 OKX 站点。")
    key, secret, passphrase = key.strip(), secret.strip(), passphrase.strip()
    if not (key and secret and passphrase):
        raise ValueError("请完整填写 API Key、Secret Key 和 Passphrase。")
    with _LOCK:
        if not ENV_PATH.exists():
            ENV_PATH.write_text("# Local OKX Demo credentials (ignored by git)\n", encoding="utf-8")
        set_key(str(ENV_PATH), "OKX_SITE", site)
        set_key(str(ENV_PATH), "OKX_API_KEY", key)
        set_key(str(ENV_PATH), "OKX_SECRET", secret)
        set_key(str(ENV_PATH), "OKX_PASSPHRASE", passphrase)


def clear_credentials() -> None:
    with _LOCK:
        if ENV_PATH.exists():
            for key in ("OKX_API_KEY", "OKX_SECRET", "OKX_PASSPHRASE"):
                unset_key(str(ENV_PATH), key)


def mask_key(api_key: str) -> str:
    if len(api_key) <= 8:
        return "****"
    return f"{api_key[:4]}****{api_key[-4:]}"


def load_ai_key() -> str:
    with _LOCK:
        data = _read_env_map()
    return (
        data.get("AI_API_KEY")
        or data.get("OPENAI_API_KEY")
        or os.environ.get("AI_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()


def save_ai_key(api_key: str) -> None:
    api_key = api_key.strip()
    if not api_key:
        raise ValueError("请输入有效的 AI API Key。")
    with _LOCK:
        if not ENV_PATH.exists():
            ENV_PATH.write_text("# Local credentials (ignored by git)\n", encoding="utf-8")
        set_key(str(ENV_PATH), "AI_API_KEY", api_key)


def ai_key_status() -> dict:
    key = load_ai_key()
    return {
        "configured": bool(key),
        "key_masked": mask_key(key) if key else "",
    }


# Legacy aliases
load_openai_key = load_ai_key
save_openai_key = save_ai_key
openai_key_status = ai_key_status


def masked_status() -> dict:
    site, creds = load_site_and_credentials()
    return {
        "configured": creds is not None,
        "site": site,
        "key_masked": mask_key(creds.key) if creds else "",
        "sites": list(SITES.keys()),
        "openai": ai_key_status(),
    }
