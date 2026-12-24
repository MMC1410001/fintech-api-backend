import re


def derive_name_from_email(email: str | None) -> str:
    if not email or "@" not in email:
        return ""
    local = email.split("@", 1)[0]
    local = re.sub(r"[0-9]+", " ", local)
    parts = [part for part in re.split(r"[._+\-]+", local) if part]
    if not parts:
        return ""
    return " ".join(part.capitalize() for part in parts[:3])


def is_placeholder_email(email: str | None) -> bool:
    if not email:
        return True
    value = email.strip().lower()
    if "@" not in value:
        return True
    local, domain = value.split("@", 1)
    if not local or not domain:
        return True
    if domain in {
        "example.com",
        "test.com",
        "mailinator.com",
        "invalid.local",
    }:
        return True
    if local in {"user", "unknown", "test", "na", "none", "placeholder"}:
        return True
    return False


def redact_email(email: str | None) -> str:
    if not email or "@" not in email:
        return ""
    local, domain = email.split("@", 1)
    if not local:
        return f"***@{domain}"
    if len(local) == 1:
        redacted_local = "*"
    elif len(local) == 2:
        redacted_local = f"{local[0]}*"
    else:
        redacted_local = f"{local[0]}{'*' * (len(local) - 2)}{local[-1]}"
    return f"{redacted_local}@{domain}"
