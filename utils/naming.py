import re
from config import get_settings


def slugify(text: str) -> str:
    """Convert text to a DNS-safe slug (lowercase, a-z0-9, hyphens, max 63 chars)."""
    slug = text.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    slug = re.sub(r"-{2,}", "-", slug)
    slug = slug.strip("-")
    return slug[:63]


def generate_namespace(user_id: int, project_name: str) -> str:
    """Generate k8s namespace: u{user_id}-{slug}. Example: u1-my-api"""
    slug = slugify(project_name)
    prefix = f"u{user_id}-"
    max_slug_len = 63 - len(prefix)
    return f"{prefix}{slug[:max_slug_len]}"


def generate_project_url(project_name: str) -> str:
    """Generate project URL: http://{slug}.{BASE_DOMAIN}"""
    settings = get_settings()
    slug = slugify(project_name)
    return f"http://{slug}.{settings.BASE_DOMAIN}"
