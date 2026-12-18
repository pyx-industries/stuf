import io
from datetime import datetime

from domain import (
    AuthenticatedPrincipal,
    File,
    FileMetadataService,
    FilePathService,
    FileUpload,
    ContentHashMismatchError,
    FileUploadError,
    InvalidContentHashError,
    InsufficientPermissionsError,
    InvalidMetadataError,
)
from domain.repositories import StorageError, StorageRepository
from public_interfaces import UploadFileRequest


class UploadFileUseCase:
    def __init__(self, storage: StorageRepository):
        self.storage = storage

    async def execute(
        self, request: UploadFileRequest, file: FileUpload, user: AuthenticatedPrincipal
    ) -> File:
        if not user.has_collection_permission(request.collection, "write"):
            raise InsufficientPermissionsError(
                f"You don't have write access to collection: {request.collection}"
            )

        # Parse and validate metadata using domain service
        metadata_dict = FileMetadataService.parse_metadata_json(request.metadata)
        if not metadata_dict and request.metadata != "{}":
            raise InvalidMetadataError("Invalid metadata JSON format")

        # Read file content. The client's hash, when it sends one, goes in the
        # storage path and is checked against the content once stored.
        file_content = await file.read()
        claimed_sha256 = None
        if request.sha256 is not None:
            claimed_sha256 = request.sha256.lower()
            if not FilePathService.SHA256_PATTERN.fullmatch(claimed_sha256):
                raise InvalidContentHashError("sha256 must be 64 hexadecimal digits")
        sha256 = claimed_sha256 or FilePathService.compute_sha256(file_content)

        # Generate timestamp and storage path using domain services
        timestamp = datetime.now()
        timestamp_str = timestamp.strftime(FilePathService.TIMESTAMP_FORMAT)
        storage_path = FilePathService.generate_storage_path(
            request.collection,
            sha256,
            user.get_identifier(),
            file.filename or "unknown",
            timestamp,
        )

        # Create upload metadata using domain service
        upload_metadata = FileMetadataService.create_upload_metadata(
            uploader=user.get_identifier(),
            upload_time=timestamp_str,
            collection=request.collection,
            original_filename=file.filename or "unknown",
            user_metadata=metadata_dict,
        )

        # Create File domain object
        domain_file = File(
            object_name=storage_path,
            collection=request.collection,
            sha256=sha256,
            owner=user.get_identifier(),
            original_filename=file.filename or "unknown",
            upload_time=timestamp_str,
            content_type=file.content_type or "application/octet-stream",
            metadata=upload_metadata,
        )

        try:
            # Set file size from actual content
            domain_file.size = len(file_content)

            # Upload using repository protocol
            success = self.storage.store_file(io.BytesIO(file_content), domain_file)

            if not success:
                raise FileUploadError("File upload operation failed")

            if FilePathService.compute_sha256(file_content) != sha256:
                self._remove_rejected(storage_path)
                raise ContentHashMismatchError(
                    "The content's SHA-256 does not match the sha256 sent"
                )

            return domain_file

        except ContentHashMismatchError:
            raise
        except StorageError as e:
            raise FileUploadError(f"Storage error during upload: {str(e)}")
        except Exception as e:
            raise FileUploadError(f"Unexpected error during upload: {str(e)}")

    def _remove_rejected(self, storage_path: str) -> None:
        """Delete an upload that failed its hash check, so nothing of it is left"""
        try:
            self.storage.delete_file(storage_path)
        except Exception as e:
            raise FileUploadError(
                f"Content hash mismatch, and the rejected upload could not be "
                f"deleted ({storage_path}): {e}"
            )
