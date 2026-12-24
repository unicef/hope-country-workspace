import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from azure.core.exceptions import ResourceExistsError
from django.core.exceptions import ImproperlyConfigured
from django.core.files.storage import storages
from storages.backends.azure_storage import AzureStorage

if TYPE_CHECKING:
    from azure.storage.blob import ContainerClient

logger = logging.getLogger(__name__)


class AzuriteManager:
    """Manage a blob container for the HCW demo."""

    def __init__(self, storage_name: str, container_options: dict[str, Any] | None = None) -> None:
        storage = storages[storage_name]
        if not isinstance(storage, AzureStorage) or not storage.connection_string:
            raise ImproperlyConfigured(f"Storage '{storage_name}' requires AzureStorage with a connection string.")

        self.container_client: ContainerClient = storage.client
        if urlsplit(self.container_client.url).hostname not in {"azurite", "localhost", "127.0.0.1", "::1"}:
            raise ImproperlyConfigured(f"Storage '{storage_name}' must point to local Azurite.")

        self._create_container(container_options)

    def _create_container(self, options: dict[str, Any] | None = None) -> None:
        try:
            self.container_client.create_container(**(options or {}))
        except ResourceExistsError:
            return
        logger.info("Container '%s' created successfully.", self.container_client.container_name)

    def list_files(self) -> list[str]:
        return list(self.container_client.list_blob_names())

    def _upload_file(self, file: Path) -> str:
        if not file.exists():
            message = f"File {file} does not exist."
            logger.warning(message)
            return message

        try:
            with file.open("rb") as source:
                blob = self.container_client.upload_blob(file.name, source, overwrite=True)
        except Exception:
            logger.exception("Failed to upload file %s.", file)
            raise
        logger.debug("Uploaded file %s.", file)
        return f"File uploaded successfully! URL: {blob.url}"

    def upload_files(self, images_src_path: Path | None = None, batch_size: int = 250) -> list[str]:
        if images_src_path is None or not images_src_path.is_dir():
            message = f"No valid directory provided for container '{self.container_client.container_name}'."
            logger.warning(message)
            return [message]

        files = [file for file in images_src_path.glob("*.*") if file.is_file()]
        with ThreadPoolExecutor(max_workers=batch_size) as executor:
            futures = [executor.submit(self._upload_file, file) for file in files]
            return [future.result() for future in as_completed(futures)]

    def delete_files(self) -> str:
        names = self.list_files()
        failed: list[str] = []
        for name in names:
            try:
                self.container_client.delete_blob(name)
            except Exception:
                failed.append(name)
                logger.exception("Failed to delete blob %s.", name)

        if failed:
            return f"Failed to delete the following blobs: {', '.join(failed)}"
        return "All files deleted successfully!" if names else "No files to delete."

    def delete_container(self) -> str:
        self.container_client.delete_container()
        return "Container has been deleted successfully!"
