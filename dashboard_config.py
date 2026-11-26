import base64
import getpass
import hashlib
import hmac
import logging
import os
import secrets
from pathlib import Path


PBKDF2_ITERATIONS = 600000


LOGGER = logging.getLogger("sensibo_dashboard")


def config_file_path():
    config_directory = os.environ.get("SENSIBO_CONFIG_DIR")
    if config_directory:
        return Path(config_directory) / ".env"
    return Path(__file__).resolve().parent / ".env"


def load_env_values():
    values = {}
    secret_file = config_file_path()
    if not secret_file.exists():
        return values
    for line in secret_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, separator, value = line.partition("=")
        if separator:
            values[name.strip()] = value.strip().strip("\"'")
    return values


def load_config(name):
    return load_env_values().get(name, "").strip() or os.environ.get(name, "").strip()


def load_api_key():
    return load_config("SENSIBO_API_KEY")


def save_api_key(api_key):
    secret_file = config_file_path()
    try:
        existing = secret_file.read_text(encoding="utf-8").splitlines() if secret_file.exists() else []
        lines = []
        key_written = False
        for line in existing:
            name, separator, _ = line.strip().partition("=")
            if separator and name.strip() == "SENSIBO_API_KEY":
                if not key_written:
                    lines.append("SENSIBO_API_KEY={}".format(api_key))
                    key_written = True
            else:
                lines.append(line)
        if not key_written:
            lines.append("SENSIBO_API_KEY={}".format(api_key))

        temporary_file = secret_file.with_name(".env.tmp")
        temporary_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(str(temporary_file), str(secret_file))
        return True
    except OSError:
        try:
            temporary_file.unlink()
        except (OSError, UnboundLocalError):
            pass
        return False


def encode_password_hash(password):
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return "pbkdf2_sha256${}${}${}".format(
        PBKDF2_ITERATIONS,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(derived).decode("ascii"),
    )


def verify_password(password, encoded_hash):
    try:
        algorithm, iterations, salt_text, expected_text = encoded_hash.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        iterations = int(iterations)
        if iterations < 100000 or iterations > 2000000:
            return False
        salt = base64.b64decode(salt_text.encode("ascii"), validate=True)
        expected = base64.b64decode(expected_text.encode("ascii"), validate=True)
    except (ValueError, TypeError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def save_auth_config(username, password_hash):
    secret_file = config_file_path()
    existing = secret_file.read_text(encoding="utf-8").splitlines() if secret_file.exists() else []
    updates = {"DASHBOARD_USERNAME": username, "DASHBOARD_PASSWORD_HASH": password_hash}
    written = set()
    lines = []
    for line in existing:
        name, separator, _ = line.strip().partition("=")
        if separator and name in updates:
            lines.append("{}={}".format(name, updates[name]))
            written.add(name)
        else:
            lines.append(line)
    for name, value in updates.items():
        if name not in written:
            lines.append("{}={}".format(name, value))
    secret_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def setup_auth():
    username = input("Dashboard username: ").strip()
    if not username or len(username) > 64:
        raise SystemExit("Brugernavnet skal være mellem 1 og 64 tegn.")
    password = getpass.getpass("Adgangskode til dashboard (mindst 8 tegn): ")
    confirmation = getpass.getpass("Bekræft adgangskoden: ")
    if len(password) < 8:
        raise SystemExit("Adgangskoden skal være mindst 8 tegn.")
    if password != confirmation:
        raise SystemExit("Adgangskoderne er ikke ens.")
    save_auth_config(username, encode_password_hash(password))
    LOGGER.info("Dashboard-login er gemt i den Git-ignorerede .env-fil.")
