# Domain Services - Complex business logic that doesn't belong in entities

from typing import Dict, Any
from datetime import datetime
import hashlib
import json
import re

from .exceptions import ReservedMetadataError


class FilePathService:
    """Domain service for generating file storage paths according to business rules"""

    PATH_SEPARATOR = "/"
    TIMESTAMP_FORMAT = "%Y%m%d-%H%M%S"

    SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")

    @staticmethod
    def compute_sha256(content: bytes) -> str:
        """The lower-case hex SHA-256 of a file's content"""
        return hashlib.sha256(content).hexdigest()

    @classmethod
    def generate_storage_path(
        cls,
        collection: str,
        sha256: str,
        username: str,
        filename: str,
        timestamp: datetime = None,
    ) -> str:
        """
        Generate storage path according to business rules:
        Format: {collection}/{sha256}/{username}/{timestamp}-{filename}

        The content hash is a leading segment so that the files with given
        content are everything under one prefix (see get_hash_prefix).
        """
        if timestamp is None:
            timestamp = datetime.now()

        sep = cls.PATH_SEPARATOR
        timestamp_str = timestamp.strftime(cls.TIMESTAMP_FORMAT)
        return (
            f"{collection}{sep}{sha256}{sep}{username}{sep}{timestamp_str}-{filename}"
        )

    @classmethod
    def get_collection_prefix(cls, collection: str) -> str:
        """Get the collection prefix for storage operations"""
        return f"{collection}{cls.PATH_SEPARATOR}"

    @classmethod
    def get_hash_prefix(cls, collection: str, sha256: str) -> str:
        """The prefix under which every file in a collection with this content is stored"""
        return f"{collection}{cls.PATH_SEPARATOR}{sha256}{cls.PATH_SEPARATOR}"


class FileMetadataService:
    """Domain service for handling file metadata transformations"""

    RESERVED_FIELDS = frozenset(
        {"uploader", "upload_time", "collection", "original_filename"}
    )

    @staticmethod
    def parse_metadata_json(metadata_json: str) -> Dict[str, Any]:
        """Parse and validate metadata JSON string"""
        try:
            parsed = json.loads(metadata_json)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    @staticmethod
    def create_upload_metadata(
        uploader: str,
        upload_time: str,
        collection: str,
        original_filename: str,
        user_metadata: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Create complete upload metadata combining system and user metadata"""
        # Storage treats keys case-insensitively, with or without this prefix
        reserved = {
            key
            for key in user_metadata
            if str(key).lower().removeprefix("x-amz-meta-")
            in FileMetadataService.RESERVED_FIELDS
        }
        if reserved:
            raise ReservedMetadataError(
                f"Metadata cannot set reserved fields: {', '.join(sorted(map(str, reserved)))}"
            )
        # System keys come last, so user metadata cannot override them
        return {
            **user_metadata,
            "uploader": uploader,
            "upload_time": upload_time,
            "collection": collection,
            "original_filename": original_filename,
        }

    @staticmethod
    def to_storage_format(metadata: Dict[str, Any]) -> Dict[str, str]:
        """Convert file metadata to storage format (all string values)"""
        storage_metadata = {}
        for key, value in metadata.items():
            if value is not None:
                storage_metadata[str(key)] = str(value)
        return storage_metadata


class FileParsingService:
    """Domain service for parsing file information from storage paths"""

    @classmethod
    def parse_storage_path(cls, object_name: str) -> Dict[str, str]:
        """
        Parse storage path to extract components
        Expected format:
        {collection}/{sha256}/{username}/{timestamp}-{original_filename}
        """
        parts = object_name.split(FilePathService.PATH_SEPARATOR)

        if len(parts) >= 4 and FilePathService.SHA256_PATTERN.fullmatch(parts[1]):
            collection = parts[0]
            sha256 = parts[1]
            owner = parts[2]
            timestamp_and_filename = parts[3]

            # The timestamp itself contains a "-", so split after its full length
            ts_len = len(
                datetime(2000, 1, 1).strftime(FilePathService.TIMESTAMP_FORMAT)
            )
            if (
                len(timestamp_and_filename) > ts_len
                and timestamp_and_filename[ts_len] == "-"
            ):
                timestamp_part = timestamp_and_filename[:ts_len]
                filename_part = timestamp_and_filename[ts_len + 1 :]
            else:
                timestamp_part = "unknown"
                filename_part = timestamp_and_filename
        else:
            # Fallback for unexpected format
            collection = parts[0] if parts else "unknown"
            sha256 = None
            owner = "unknown"
            timestamp_part = "unknown"
            filename_part = object_name.split(FilePathService.PATH_SEPARATOR)[-1]

        return {
            "collection": collection,
            "sha256": sha256,
            "owner": owner,
            "timestamp": timestamp_part,
            "original_filename": filename_part,
        }
