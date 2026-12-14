import re

def versioned_project_name(base_name, existing_count):
    """Base name for the first generation, then .v01, .v02, etc."""
    base = str(base_name or "TrustPilot project").strip()
    count = max(0, int(existing_count))
    return base if count == 0 else f"{base}.v{count:02d}"
