import re


def safe_name(text):
    """text, usable as a file name."""
    return re.sub(r'[<>:"/\\|?*]+', "_", text).strip(" .") or "photos"
