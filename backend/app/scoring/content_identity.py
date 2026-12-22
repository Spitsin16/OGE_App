"""Use the same catalog identity rules for every scoring adapter."""

from re import fullmatch


def content_identity(task_id: int, content_source) -> tuple[str, str, str]:
    if content_source is None:
        return f"legacy-task:{task_id}", "legacy", "legacy_db_id"

    if content_source.task_id != task_id:
        raise ValueError("content source mismatch")
    digest = content_source.content_sha256
    if not isinstance(digest, str) or fullmatch(r"[0-9a-fA-F]{64}", digest) is None:
        raise ValueError("invalid content hash")

    version = digest.lower()
    return f"sha256:{version}", version, "exact_group_hash"
